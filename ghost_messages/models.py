import uuid

from django.conf import settings
from django.db import models


class MessagingDevice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    public_identity = models.BinaryField()
    token_digest = models.CharField(max_length=64, editable=False)
    token_expires_at = models.DateTimeField(null=True, editable=False)
    registered_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True)

class VerifiedMessagingNumber(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    number_digest = models.CharField(max_length=64, unique=True)
    verified_at = models.DateTimeField(auto_now=True)

class MessagingProfile(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    username = models.CharField(max_length=24, unique=True)
    avatar = models.BinaryField(default=bytes, blank=True)
    wallpaper = models.CharField(max_length=12, default="default")

class PhoneVerificationBudget(models.Model):
    key = models.CharField(max_length=96, primary_key=True)
    window = models.PositiveBigIntegerField()
    attempts = models.PositiveSmallIntegerField()
