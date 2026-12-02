from datetime import timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import MessagingDevice

MAX_PUBLIC_IDENTITY_BYTES = 4096


def require_active_account(account):
    if not account.is_authenticated or not account.is_active:
        raise PermissionDenied("An active account is required.")


@transaction.atomic
def register(*, owner, public_identity):
    require_active_account(owner)
    if not isinstance(public_identity, bytes) or not 1 <= len(public_identity) <= MAX_PUBLIC_IDENTITY_BYTES:
        raise ValidationError("Invalid public identity size.")
    get_user_model().objects.select_for_update().only("pk").get(pk=owner.pk)
    token = token_urlsafe(32)
    digest = sha256(token.encode("ascii")).hexdigest()
    expires_at = timezone.now() + timedelta(hours=1)
    device = MessagingDevice.objects.filter(
        owner=owner, public_identity=public_identity, revoked_at__isnull=True,
    ).order_by("-registered_at", "id").first()
    if device is None:
        device = MessagingDevice.objects.create(
            owner=owner, public_identity=public_identity, token_digest=digest, token_expires_at=expires_at,
        )
    else:
        device.token_digest = digest
        device.token_expires_at = expires_at
        device.save(update_fields=["token_digest", "token_expires_at"])
    return device, token


def verify_device_token(device, token):
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        raise PermissionDenied("Invalid messaging device credential.")
    presented = sha256(token.encode("ascii")).hexdigest()
    if (device.token_expires_at is None or device.token_expires_at <= timezone.now()
            or not compare_digest(presented, device.token_digest)):
        raise PermissionDenied("Invalid messaging device credential.")


def owned_active_device(owner, device_id, *, lock=False):
    require_active_account(owner)
    devices = MessagingDevice.objects.select_for_update() if lock else MessagingDevice.objects
    device = devices.filter(pk=device_id, owner=owner, revoked_at__isnull=True).first()
    if device is None:
        raise PermissionDenied("An active device owned by this account is required.")
    return device


@transaction.atomic
def revoke(*, owner, device_id):
    device = owned_active_device(owner, device_id, lock=True)
    device.revoked_at = timezone.now()
    device.save(update_fields=["revoked_at"])
