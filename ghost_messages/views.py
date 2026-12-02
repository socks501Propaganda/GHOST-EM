import base64
import binascii
import json
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .devices import owned_active_device, register, verify_device_token
from .models import MessagingDevice, VerifiedMessagingNumber
from .profile import USERNAME

MAX_REQUEST_BYTES = 8192


@never_cache
@csrf_protect
@require_http_methods(["POST"])
def messaging(request, action):
    if not settings.GHOST_MESSAGES_PILOT or action not in {"register", "identity"}:
        return JsonResponse({"error": "Messaging action unavailable."}, status=404)
    user = request.user
    if not user.is_authenticated or not user.is_active:
        return JsonResponse({"error": "Sign in to Ghost-Em."}, status=401)
    if not VerifiedMessagingNumber.objects.filter(owner=user).exists():
        return JsonResponse({"error": "Verify your phone number first."}, status=403)
    try:
        size = int(request.headers.get("Content-Length", "0"))
        if not 0 < size <= MAX_REQUEST_BYTES:
            return JsonResponse({"error": "Invalid request size."}, status=413)
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
        if action == "register":
            device, token = register(
                owner=user, public_identity=base64.b64decode(data["identity"], validate=True)
            )
            return JsonResponse({"device": device.pk, "token": token}, status=201)

        device = owned_active_device(user, UUID(data["device"]))
        verify_device_token(device, request.headers.get("X-Ghost-Messaging-Token"))
        peers = MessagingDevice.objects.filter(
            revoked_at__isnull=True, owner__is_active=True,
            owner__verifiedmessagingnumber__isnull=False,
        )
        if "username" in data:
            username = data["username"]
            if not isinstance(username, str) or not USERNAME.fullmatch(username):
                raise ValueError
            peer = peers.filter(owner__messagingprofile__username=username).exclude(
                owner=user,
            ).order_by("-registered_at", "id").first()
        else:
            peer = peers.filter(pk=UUID(data["peer"])).first()
        if peer is None:
            return JsonResponse({"error": "Messaging device unavailable."}, status=404)
        return JsonResponse({
            "device": peer.pk,
            "identity": base64.b64encode(peer.public_identity).decode("ascii"),
        })
    except PermissionDenied:
        return JsonResponse({"error": "Messaging device access denied."}, status=403)
    except (KeyError, TypeError, ValueError, AttributeError, ValidationError, binascii.Error):
        return JsonResponse({"error": "Invalid messaging request."}, status=400)
