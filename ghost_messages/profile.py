import re
from io import BytesIO

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import MessagingProfile, VerifiedMessagingNumber

USERNAME = re.compile(r"[a-z][a-z0-9_]{2,23}\Z")
WALLPAPERS = {"default", "slate", "forest", "violet"}
MAX_UPLOAD = 2 * 1024 * 1024


def encode_avatar(upload):
    with Image.open(upload, formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("Image is too large.")
        image = ImageOps.exif_transpose(image)
        image.thumbnail((384, 384))
        output = BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=85)
        return output.getvalue()


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def messaging_profile(request, action):
    if not settings.GHOST_MESSAGES_SMS_PILOT or action not in {"settings", "avatar", "status"}:
        return JsonResponse({"error": "Messaging profiles are unavailable."}, status=404)
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"error": "Sign in to Ghost-Em."}, status=401)
    verified = VerifiedMessagingNumber.objects.filter(owner=request.user).exists()
    if action == "status":
        if request.method != "GET":
            return HttpResponse(status=405, headers={"Allow": "GET"})
        return JsonResponse({
            "phone_verified": verified,
            "profile_ready": verified and MessagingProfile.objects.filter(owner=request.user).exists(),
            "relay_enabled": settings.GHOST_MESSAGES_PILOT,
        })
    if not verified:
        return JsonResponse({"error": "Verify your phone number first."}, status=403)
    profile = MessagingProfile.objects.filter(owner=request.user).first()
    if action == "avatar":
        if request.method != "GET":
            return HttpResponse(status=405, headers={"Allow": "GET"})
        if not profile or not profile.avatar:
            return HttpResponse(status=404)
        return HttpResponse(bytes(profile.avatar), content_type="image/jpeg",
                            headers={"X-Content-Type-Options": "nosniff"})
    if request.method == "POST":
        try:
            if not 0 < int(request.headers.get("Content-Length", "0")) <= MAX_UPLOAD + 16384:
                raise ValueError
            username = request.POST.get("username", "").strip().lower()
            wallpaper = request.POST.get("wallpaper", "default")
            if not USERNAME.fullmatch(username):
                return JsonResponse({"error": "Use 3–24 letters, digits, or underscores, starting with a letter."}, status=400)
            if wallpaper not in WALLPAPERS:
                return JsonResponse({"error": "Choose a supported chat wallpaper."}, status=400)
            changes = {"username": username, "wallpaper": wallpaper}
            upload = request.FILES.get("avatar")
            if upload:
                if upload.size > MAX_UPLOAD:
                    raise ValueError
                changes["avatar"] = encode_avatar(upload)
            elif request.POST.get("remove_avatar") == "1":
                changes["avatar"] = b""
            with transaction.atomic():
                profile, _ = MessagingProfile.objects.update_or_create(owner=request.user, defaults=changes)
        except IntegrityError:
            return JsonResponse({"error": "That username is unavailable."}, status=409)
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
            return JsonResponse({"error": "Upload a valid JPEG, PNG, or WebP up to 2 MB."}, status=400)
    return JsonResponse({
        "username": profile.username if profile else "",
        "wallpaper": profile.wallpaper if profile else "default",
        "has_avatar": bool(profile and profile.avatar),
    })
