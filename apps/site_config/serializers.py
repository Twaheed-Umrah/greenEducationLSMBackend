from rest_framework import serializers

from apps.common.sanitize import clean_text

from . import webhooks
from .models import ApiKey, WebhookEndpoint

SCOPES = ("read:courses", "read:enrollments", "read:certificates")


class WebhookSerializer(serializers.ModelSerializer):
    url = serializers.URLField(max_length=500)
    events = serializers.ListField(child=serializers.ChoiceField(choices=webhooks.EVENTS), required=False, default=list, max_length=len(webhooks.EVENTS))

    class Meta:
        model = WebhookEndpoint
        fields = ("id", "url", "events", "is_active", "last_status", "created_at")
        read_only_fields = ("last_status", "created_at")

    def validate_url(self, v):
        try:
            webhooks.assert_public_url(v)
        except webhooks.UnsafeURL as e:
            raise serializers.ValidationError(str(e))
        return v


class ApiKeySerializer(serializers.ModelSerializer):
    name = serializers.CharField(max_length=80)
    scopes = serializers.ListField(child=serializers.ChoiceField(choices=SCOPES), required=False, default=list)

    class Meta:
        model = ApiKey
        fields = ("id", "name", "prefix", "scopes", "is_active", "last_used_at", "created_at")
        read_only_fields = ("prefix", "last_used_at", "created_at")

    def validate_name(self, v):
        v = clean_text(v).strip()
        if not v:
            raise serializers.ValidationError("Name is required.")
        return v


class AuditLogSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    actor = serializers.IntegerField(source="actor_id", allow_null=True)
    actor_email = serializers.CharField()
    action = serializers.CharField()
    target_type = serializers.CharField()
    target_id = serializers.CharField()
    target_repr = serializers.CharField()
    metadata = serializers.JSONField()
    ip_address = serializers.CharField(allow_null=True)
    request_id = serializers.CharField()
