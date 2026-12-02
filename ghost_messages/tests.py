from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings

from .devices import owned_active_device, register, revoke, verify_device_token
from .relay import LiveRelay


class DeviceDirectoryTests(TestCase):
    def test_messaging_schema_has_no_conversation_tables(self):
        owner = get_user_model().objects.create_user("sender")
        device, token = register(owner=owner, public_identity=b"test-public-key")
        self.assertNotEqual(device.token_digest, token)
        verify_device_token(owned_active_device(owner, device.pk), token)
        self.assertEqual(
            [name for name in connection.introspection.table_names()
             if name.startswith("ghost_messages_")],
            ["ghost_messages_messagingdevice", "ghost_messages_messagingprofile", "ghost_messages_phoneverificationbudget", "ghost_messages_verifiedmessagingnumber"],
        )
        revoke(owner=owner, device_id=device.pk)
        with self.assertRaises(PermissionDenied):
            owned_active_device(owner, device.pk)

    def test_same_active_identity_keeps_device_id_and_rotates_token(self):
        owner = get_user_model().objects.create_user("returning")
        previous, old_token = register(owner=owner, public_identity=b"public-key")
        current, new_token = register(owner=owner, public_identity=b"public-key")
        self.assertEqual(previous.pk, current.pk)
        with self.assertRaises(PermissionDenied):
            verify_device_token(current, old_token)
        verify_device_token(current, new_token)


    def test_expired_and_preexisting_tokens_are_rejected(self):
        from django.utils import timezone

        owner = get_user_model().objects.create_user("expiring")
        device, token = register(owner=owner, public_identity=b"key")
        for expiry in (None, timezone.now()):
            device.token_expires_at = expiry
            with self.assertRaises(PermissionDenied):
                verify_device_token(device, token)


    @override_settings(GHOST_MESSAGES_PILOT=True)
    def test_old_message_storage_actions_are_unavailable(self):
        owner = get_user_model().objects.create_user("sender")
        self.client.force_login(owner)
        for action in ("send", "inbox", "ack"):
            response = self.client.post(f"/messages/pilot/{action}/", secure=True)
            self.assertEqual(response.status_code, 404)


class LiveRelayTests(SimpleTestCase):
    async def test_offline_message_is_never_replayed(self):
        relay = LiveRelay()
        sender, recipient = uuid4(), uuid4()
        delivered = []

        async def source(*args):
            self.fail("Unexpected delivery to sender")

        async def destination(device, payload):
            delivered.append((device, payload))

        relay.connect(sender, source)
        self.assertFalse(await relay.forward(sender, source, recipient, b"offline"))
        relay.connect(recipient, destination)
        self.assertEqual(delivered, [])
        self.assertTrue(await relay.forward(sender, source, recipient, b"live"))
        relay.disconnect(recipient, destination)
        self.assertFalse(await relay.forward(sender, source, recipient, b"disconnected"))
        self.assertEqual(delivered, [(sender, b"live")])

    async def test_obsolete_connection_cannot_send_or_disconnect_the_replacement(self):
        relay = LiveRelay()
        sender, recipient = uuid4(), uuid4()

        async def original(*args):
            pass

        async def replacement(*args):
            pass

        relay.connect(sender, original)
        relay.connect(sender, replacement)
        relay.disconnect(sender, original)
        with self.assertRaises(PermissionError):
            await relay.forward(sender, original, recipient, b"frame")
        self.assertFalse(await relay.forward(sender, replacement, recipient, b"frame"))

    async def test_failed_socket_delivery_is_not_retained(self):
        relay = LiveRelay()
        sender, recipient = uuid4(), uuid4()

        async def unavailable(*args):
            raise OSError

        relay.connect(sender, unavailable)
        relay.connect(recipient, unavailable)
        self.assertFalse(await relay.forward(sender, unavailable, recipient, b"frame"))
        self.assertFalse(await relay.forward(sender, unavailable, recipient, b"retry"))
import json
from unittest.mock import AsyncMock, patch

from asgiref.testing import ApplicationCommunicator

from .socket_transport import RELAY_PATH, websocket


@override_settings(GHOST_MESSAGES_PILOT=True)
class LiveSocketTests(SimpleTestCase):
    async def connect(self, device, token="test"):
        client = ApplicationCommunicator(websocket, {"path": RELAY_PATH})
        await client.send_input({"type": "websocket.connect"})
        self.assertEqual((await client.receive_output())["type"], "websocket.accept")
        await client.send_input({
            "type": "websocket.receive",
            "text": json.dumps({"device": str(device), "token": token}),
        })
        return client

    async def test_live_forwarding_and_no_storage_for_offline_peer(self):
        sender, recipient = uuid4(), uuid4()
        with patch("ghost_messages.socket_transport.authenticate", new_callable=AsyncMock), patch(
            "ghost_messages.socket_transport.device_is_active", new=AsyncMock(return_value=True),
        ):
            source = await self.connect(sender)
            self.assertEqual((await source.receive_output())["text"], "ready")
            await source.send_input({"type": "websocket.receive", "bytes": recipient.bytes + b"offline"})
            self.assertEqual((await source.receive_output())["text"], "unavailable")
            target = await self.connect(recipient)
            self.assertEqual((await target.receive_output())["text"], "ready")
            self.assertTrue(await target.receive_nothing(timeout=0.05))
            await source.send_input({"type": "websocket.receive", "bytes": recipient.bytes + b"live"})
            self.assertEqual((await target.receive_output())["bytes"], sender.bytes + b"live")
            self.assertEqual((await source.receive_output())["text"], "forwarded")
            for client in (source, target):
                await client.send_input({"type": "websocket.disconnect"})
                await client.wait()

    async def test_authentication_failure_closes_connection(self):
        with patch(
            "ghost_messages.socket_transport.authenticate", new=AsyncMock(side_effect=PermissionDenied),
        ):
            client = await self.connect(uuid4(), token="wrong")
            self.assertEqual(await client.receive_output(), {"type": "websocket.close", "code": 1008})
            await client.wait()

@override_settings(GHOST_MESSAGES_SMS_PILOT=True)
class PhoneRegistrationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("phone-owner")
        self.other = get_user_model().objects.create_user("other-owner")
        self.client.force_login(self.owner)
        self.number = "+12025550101"

    def post(self, action, **values):
        return self.client.post(
            f"/messages/phone/{action}/", data={"phone": self.number, **values},
            content_type="application/json", secure=True,
        )

    @patch("ghost_messages.phone_registration.provider_request")
    def test_registration_requires_provider_approval(self, provider):
        from .models import VerifiedMessagingNumber

        provider.side_effect = ["pending", "pending", "approved"]
        challenge = self.post("start").json()["challenge"]
        self.assertEqual(self.post("verify", challenge=challenge, code="123456").status_code, 400)
        self.assertFalse(VerifiedMessagingNumber.objects.exists())
        self.assertTrue(self.post("verify", challenge=challenge, code="123456").json()["verified"])
        registration = VerifiedMessagingNumber.objects.get(owner=self.owner)
        self.assertNotEqual(registration.number_digest, self.number)
        self.assertEqual(len(registration.number_digest), 64)

    @patch("ghost_messages.phone_registration.provider_request", return_value="pending")
    def test_challenge_is_bound_to_account_and_phone(self, provider):
        challenge = self.post("start").json()["challenge"]
        self.client.force_login(self.other)
        self.assertEqual(self.post("verify", challenge=challenge, code="123456").status_code, 400)
        self.client.force_login(self.owner)
        self.number = "+12025550102"
        self.assertEqual(self.post("verify", challenge=challenge, code="123456").status_code, 400)
        self.assertEqual(provider.call_count, 1)

    @patch("ghost_messages.phone_registration.provider_request", return_value="pending")
    def test_sms_send_limit_applies_across_numbers(self, provider):
        for suffix in range(3):
            self.number = f"+1202555010{suffix}"
            self.assertEqual(self.post("start").status_code, 201)
        self.number = "+12025550109"
        self.assertEqual(self.post("start").status_code, 429)
        self.assertEqual(provider.call_count, 3)


@override_settings(GHOST_MESSAGES_SMS_PILOT=True)
class MessagingProfileTests(TestCase):
    def test_profile_and_avatar_are_owned_by_verified_account(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        from .models import VerifiedMessagingNumber

        owner = get_user_model().objects.create_user("owner")
        other = get_user_model().objects.create_user("other")
        status_url = "/messages/profile/status/"
        settings_url = "/messages/profile/settings/"
        avatar_url = "/messages/profile/avatar/"
        self.assertEqual(self.client.get(status_url, secure=True).status_code, 401)
        self.client.force_login(owner)
        self.assertFalse(self.client.get(status_url, secure=True).json()["phone_verified"])
        self.assertEqual(self.client.get(settings_url, secure=True).status_code, 403)
        VerifiedMessagingNumber.objects.create(owner=owner, number_digest="one")
        self.assertFalse(self.client.get(status_url, secure=True).json()["profile_ready"])
        png = BytesIO()
        Image.new("RGB", (10, 10)).save(png, "PNG")
        response = self.client.post(settings_url, {
            "username": "Ghost_Em", "wallpaper": "forest",
            "avatar": SimpleUploadedFile("photo.png", png.getvalue()),
        }, secure=True)
        self.assertEqual(response.json(), {"username": "ghost_em", "wallpaper": "forest", "has_avatar": True})
        self.assertEqual(self.client.get(avatar_url, secure=True)["Content-Type"], "image/jpeg")
        self.assertTrue(self.client.get(status_url, secure=True).json()["profile_ready"])
        VerifiedMessagingNumber.objects.create(owner=other, number_digest="two")
        self.client.force_login(other)
        self.assertEqual(self.client.get(avatar_url, secure=True).status_code, 404)
        self.assertEqual(self.client.post(settings_url, {"username": "ghost_em"}, secure=True).status_code, 409)

@override_settings(GHOST_MESSAGES_PILOT=True)
class ChatDiscoveryTests(TestCase):
    def test_exact_username_requires_verified_accounts_and_active_device(self):
        from .models import MessagingProfile, VerifiedMessagingNumber

        users = get_user_model().objects
        sender = users.create_user("sender")
        recipient = users.create_user("recipient")
        source, token = register(owner=sender, public_identity=b"source-key")
        target, _ = register(owner=recipient, public_identity=b"target-key")
        MessagingProfile.objects.create(owner=recipient, username="recipient_1")
        self.client.force_login(sender)

        def lookup(presented_token=token, username="recipient_1"):
            return self.client.post(
                "/messages/pilot/identity/",
                {"device": str(source.pk), "username": username},
                content_type="application/json", secure=True,
                headers={"X-Ghost-Messaging-Token": presented_token},
            )

        self.assertEqual(lookup().status_code, 403)
        VerifiedMessagingNumber.objects.create(owner=sender, number_digest="sender")
        self.assertEqual(lookup().status_code, 404)
        VerifiedMessagingNumber.objects.create(owner=recipient, number_digest="recipient")
        self.assertEqual(lookup("invalid").status_code, 403)
        self.assertEqual(lookup(username="recipient").status_code, 404)
        self.assertEqual(lookup().json(), {"device": str(target.pk), "identity": "dGFyZ2V0LWtleQ=="})
        revoke(owner=recipient, device_id=target.pk)
        self.assertEqual(lookup().status_code, 404)
