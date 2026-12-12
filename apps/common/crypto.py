"""Field-level encryption (Fernet) for bank details, PAN, GSTIN and OTP payloads in transit."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models

PREFIX = "enc:"


def _fernet() -> Fernet:
    key = settings.FIELD_ENCRYPTION_KEY
    if not key:
        if settings.DEBUG or getattr(settings, "TESTING", False) or settings.SECRET_KEY.startswith("dev-only"):
            key = base64.urlsafe_b64encode(hashlib.sha256(("fe:" + settings.SECRET_KEY).encode()).digest()).decode()
        else:
            raise ImproperlyConfigured("FIELD_ENCRYPTION_KEY must be set.")
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(text: str) -> str:
    return PREFIX + _fernet().encrypt(text.encode()).decode()


def decrypt(value: str) -> str:
    if not value or not value.startswith(PREFIX):
        return value
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode()).decode()
    except InvalidToken:
        return ""


class EncryptedTextField(models.TextField):
    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return encrypt(value) if value else value

    def from_db_value(self, value, expression, connection):
        return decrypt(value) if value else value

    def to_python(self, value):
        return value
