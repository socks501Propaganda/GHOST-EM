"""SMS registration for signed-in pilot users. No message content passes here."""
import base64
import json
import os
import re
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST
from django.conf import settings

from .models import PhoneVerificationBudget, VerifiedMessagingNumber

NUMBER = re.compile(r"\+[1-9][0-9]{7,14}\Z")
CODE = re.compile(r"[0-9]{4,10}\Z")
SALT = "ghost-messaging-phone-registration-v1"


def take_attempt(key, window, limit):
    counters = PhoneVerificationBudget.objects
    counter, created = counters.get_or_create(key=key, defaults={"window": window, "attempts": 1})
    if created:
        return True
    if counter.window < window and counters.filter(key=key, window__lt=window).update(
        window=window, attempts=1,
    ):
        return True
    return bool(counters.filter(key=key, window=window, attempts__lt=limit).update(
        attempts=F("attempts") + 1,
    ))


def allow_attempt(action, account_id, digest):
    now = int(time())
    if action == "start":
        return (
            take_attempt(f"start:account:{account_id}", now // 600, 3)
            and take_attempt(f"start:number:{digest}", now // 600, 3)
            and take_attempt("start:global", now // 60, 20)
        )
    return take_attempt(f"verify:account:{account_id}", now // 600, 8)


def throttled():
    return JsonResponse({"error": "Too many attempts. Try again later."}, status=429,
                        headers={"Retry-After": "600"})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def provider_request(action, fields):
    account, token, service = (os.getenv(key, "") for key in (
        "GHOST_VERIFY_ACCOUNT_SID", "GHOST_VERIFY_AUTH_TOKEN", "GHOST_VERIFY_SERVICE_SID",
    ))
    if not re.fullmatch(r"AC[0-9a-fA-F]{32}", account) or not token or not re.fullmatch(
        r"VA[0-9a-fA-F]{32}", service
    ):
        raise ImproperlyConfigured("SMS verification provider is not configured.")
    auth = base64.b64encode(f"{account}:{token}".encode("ascii")).decode("ascii")
    url = f"https://verify.twilio.com/v2/Services/{service}/{action}"
    request = Request(url, data=urlencode(fields).encode("ascii"), headers={
        "Authorization": "Basic " + auth,
        "Content-Type": "application/x-www-form-urlencoded",
    })
    with build_opener(NoRedirect()).open(request, timeout=8) as response:
        return json.load(response)["status"]


@never_cache
@csrf_protect
@require_POST
def phone_registration(request, action):
    if not getattr(settings, "GHOST_MESSAGES_SMS_PILOT", False) or action not in {"start", "verify"}:
        return JsonResponse({"error": "Phone registration is unavailable."}, status=404)
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"error": "Sign in to Ghost-Em."}, status=401)
    try:
        if not 0 < int(request.headers.get("Content-Length", "0")) <= 1024:
            return JsonResponse({"error": "Invalid registration request."}, status=400)
        data = json.loads(request.body)
        number = data["phone"]
        if not isinstance(number, str) or not NUMBER.fullmatch(number):
            raise ValueError
        digest = salted_hmac(SALT, number, algorithm="sha256").hexdigest()
        if action == "start":
            if not allow_attempt(action, request.user.pk, digest):
                return throttled()
            if provider_request("Verifications", {"To": number, "Channel": "sms"}) != "pending":
                return JsonResponse({"error": "Could not start verification."}, status=502)
            challenge = signing.dumps([request.user.pk, digest], salt=SALT)
            return JsonResponse({"challenge": challenge}, status=201)

        binding = signing.loads(data["challenge"], salt=SALT, max_age=600)
        code = data["code"]
        if binding != [request.user.pk, digest] or not isinstance(code, str) or not CODE.fullmatch(code):
            raise ValueError
        if not allow_attempt(action, request.user.pk, digest):
            return throttled()
        if provider_request("VerificationCheck", {"To": number, "Code": code}) != "approved":
            return JsonResponse({"error": "Code not accepted."}, status=400)
        with transaction.atomic():
            VerifiedMessagingNumber.objects.update_or_create(
                owner=request.user, defaults={"number_digest": digest},
            )
        return JsonResponse({"verified": True})
    except (signing.BadSignature, TypeError, ValueError, KeyError):
        return JsonResponse({"error": "Invalid or expired registration request."}, status=400)
    except IntegrityError:
        return JsonResponse({"error": "That number is already registered."}, status=409)
    except HTTPError as error:
        if error.code == 429:
            return JsonResponse({"error": "Try again later."}, status=429)
        if action == "verify" and error.code in {400, 404}:
            return JsonResponse({"error": "Code not accepted or expired."}, status=400)
        return JsonResponse({"error": "SMS verification is unavailable."}, status=502)
    except (ImproperlyConfigured, URLError, TimeoutError):
        return JsonResponse({"error": "SMS verification is unavailable."}, status=503)
