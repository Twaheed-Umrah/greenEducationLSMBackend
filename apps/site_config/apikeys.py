import hashlib
import secrets

from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication

from .models import ApiKey

PREFIX = "lms_"


def make_key() -> tuple[str, str, str]:
    raw = PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:10], hashlib.sha256(raw.encode()).hexdigest()


class ApiKeyAuthentication(BaseAuthentication):
    """`X-API-Key: lms_...`. Keys are stored hashed; the lookup is by prefix then constant-time hash comparison."""

    def authenticate(self, request):
        raw = request.META.get("HTTP_X_API_KEY")
        if not raw:
            return None
        key = ApiKey.objects.filter(prefix=raw[:10], is_active=True).first()
        if not key or not secrets.compare_digest(key.key_hash, hashlib.sha256(raw.encode()).hexdigest()):
            raise exceptions.AuthenticationFailed("Invalid API key.")
        ApiKey.objects.filter(pk=key.pk).update(last_used_at=timezone.now())
        return (None, key)

    def authenticate_header(self, request):
        return "X-API-Key"
