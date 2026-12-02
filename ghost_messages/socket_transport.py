"""ASGI WebSocket transport for the opt-in messaging pilot."""
import asyncio
import json
from time import monotonic
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from .devices import verify_device_token
from .models import MessagingDevice
from .relay import LiveRelay, MAX_FRAME_BYTES

RELAY_PATH = "/messages/pilot/live/"
AUTH_TIMEOUT = 8
DELIVERY_TIMEOUT = 3
relay = LiveRelay()


@sync_to_async
def authenticate(device_id, token):
    device = MessagingDevice.objects.filter(
        pk=device_id, revoked_at__isnull=True, owner__is_active=True,
        owner__verifiedmessagingnumber__isnull=False,
    ).first()
    if device is None:
        raise PermissionDenied
    verify_device_token(device, token)
    return device.token_digest


@sync_to_async
def device_is_active(device_id, token_digest):
    return MessagingDevice.objects.filter(
        pk=device_id, token_digest=token_digest, revoked_at__isnull=True, owner__is_active=True,
        owner__verifiedmessagingnumber__isnull=False, token_expires_at__gt=timezone.now(),
    ).exists()


async def websocket(scope, receive, send):
    event = await receive()
    if event["type"] != "websocket.connect":
        return
    if scope["path"] != RELAY_PATH or not settings.GHOST_MESSAGES_PILOT:
        await send({"type": "websocket.close", "code": 1008})
        return
    await send({"type": "websocket.accept"})
    try:
        event = await asyncio.wait_for(receive(), AUTH_TIMEOUT)
        if event["type"] == "websocket.disconnect":
            return
        raw = event.get("text")
        if not isinstance(raw, str) or len(raw) > 256:
            raise ValueError
        credentials = json.loads(raw)
        device = UUID(credentials["device"])
        token_digest = await authenticate(device, credentials["token"])
    except (TimeoutError, PermissionDenied, ValueError, KeyError, TypeError, AttributeError):
        await send({"type": "websocket.close", "code": 1008})
        return

    write_lock = asyncio.Lock()

    async def deliver(sender, body):
        if not await device_is_active(device, token_digest):
            raise OSError("Destination unavailable")
        async with write_lock:
            await send({"type": "websocket.send", "bytes": sender.bytes + body})

    async def status(value):
        async with write_lock:
            await send({"type": "websocket.send", "text": value})

    relay.connect(device, deliver)
    try:
        await status("ready")
        window = monotonic()
        count = 0
        while True:
            event = await receive()
            if event["type"] == "websocket.disconnect":
                return
            frame = event.get("bytes")
            if not isinstance(frame, bytes) or not 16 < len(frame) <= 16 + MAX_FRAME_BYTES:
                await status("invalid-frame")
                continue
            now = monotonic()
            if now - window >= 1:
                window, count = now, 0
            count += 1
            if count > 8:
                await status("rate-limited")
                continue
            if not await device_is_active(device, token_digest):
                await send({"type": "websocket.close", "code": 1008})
                return
            recipient = UUID(bytes=frame[:16])
            try:
                forwarded = await asyncio.wait_for(
                    relay.forward(device, deliver, recipient, frame[16:]), DELIVERY_TIMEOUT
                )
            except TimeoutError:
                forwarded = False
            except PermissionError:
                await send({"type": "websocket.close", "code": 1008})
                return
            await status("forwarded" if forwarded else "unavailable")
    except OSError:
        return
    finally:
        relay.disconnect(device, deliver)
