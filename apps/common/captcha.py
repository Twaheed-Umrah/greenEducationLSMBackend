"""CAPTCHA verification. Fails CLOSED: when a challenge is required but no provider is configured, verification is refused."""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)
ENDPOINTS = {"recaptcha": "https://www.google.com/recaptcha/api/siteverify", "hcaptcha": "https://hcaptcha.com/siteverify",
             "turnstile": "https://challenges.cloudflare.com/turnstile/v0/siteverify"}


def captcha_configured() -> bool:
    return bool(settings.CAPTCHA_PROVIDER in ENDPOINTS and settings.CAPTCHA_SECRET)


def verify_captcha(token: str, ip: str | None = None) -> bool:
    if not captcha_configured() or not token:
        return False
    try:
        r = requests.post(ENDPOINTS[settings.CAPTCHA_PROVIDER], data={"secret": settings.CAPTCHA_SECRET, "response": token, "remoteip": ip or ""}, timeout=5)
        return bool(r.ok and r.json().get("success"))
    except Exception:
        logger.warning("captcha verification unavailable", exc_info=True)
        return False
