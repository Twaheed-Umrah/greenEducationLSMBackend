from django.conf import settings
from django.db import models

from apps.common.crypto import EncryptedTextField
from apps.common.models import TimeStampedModel


class PlatformSetting(TimeStampedModel):
    key = models.CharField(max_length=80, unique=True)
    value = models.JSONField(default=dict, blank=True)  # {"v": <value>}
    is_secret = models.BooleanField(default=False)
    secret_value = EncryptedTextField(blank=True)
    description = models.CharField(max_length=200, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class FeatureToggle(TimeStampedModel):
    key = models.CharField(max_length=60, unique=True)
    enabled = models.BooleanField(default=False)
    description = models.CharField(max_length=200, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class WebhookEndpoint(TimeStampedModel):
    """Outbound webhook subscribers (e.g. an external CRM). The signing secret is encrypted and shown once."""

    url = models.URLField(max_length=500)
    events = models.JSONField(default=list, blank=True)
    secret = EncryptedTextField()
    is_active = models.BooleanField(default=True)
    last_status = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")


class ApiKey(TimeStampedModel):
    name = models.CharField(max_length=80)
    prefix = models.CharField(max_length=10, unique=True)
    key_hash = models.CharField(max_length=64)
    scopes = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
