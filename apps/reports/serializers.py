import re

from django.utils import timezone
from rest_framework import serializers

from apps.accounts.models import User
from apps.common.models import ExportJob

from . import registry
from .models import ScheduledReport


class ExportRequestSerializer(serializers.Serializer):
    fmt = serializers.ChoiceField(choices=["csv", "xlsx", "pdf"], default="csv")
    params = serializers.DictField(required=False, default=dict)

    def validate_params(self, v):
        registry.parse_params(v)            # fail fast on bad dates/ids
        return {k: str(x) for k, x in v.items() if k in ("from", "to", "course", "limit", "days")}


class ExportJobSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = ExportJob
        fields = ("id", "kind", "fmt", "params", "status", "row_count", "error", "expires_at", "created_at", "download_url")

    def get_download_url(self, j):
        if j.status != "ready" or not j.file or (j.expires_at and j.expires_at < timezone.now()):
            return None
        from apps.common.uploads import signed_media_url

        return signed_media_url("export", j.pk, self.context["request"].user.pk)


class ScheduledReportSerializer(serializers.ModelSerializer):
    recipients = serializers.ListField(child=serializers.EmailField(), min_length=1, max_length=10)
    params = serializers.DictField(required=False, default=dict)

    class Meta:
        model = ScheduledReport
        fields = ("id", "name", "report", "params", "fmt", "recipients", "frequency", "next_run_at", "last_run_at", "last_status", "is_active")
        read_only_fields = ("last_run_at", "last_status")

    def validate_report(self, v):
        r = registry.REPORTS.get(v)
        if not r:
            raise serializers.ValidationError("Unknown report.")
        if r.sensitive:
            # financial reports may only be scheduled by people who can view finance data (checked in the view); nothing else to do here
            pass
        return v

    def validate_params(self, v):
        registry.parse_params(v)
        return {k: str(x) for k, x in v.items() if k in ("from", "to", "course", "limit", "days")}

    def validate_recipients(self, v):
        v = [e.lower() for e in dict.fromkeys(v)]
        staff = set(User.objects.filter(email__in=v, status="active", role__in=("super_admin", "admin", "sub_admin", "support")).values_list("email", flat=True))
        missing = [e for e in v if e not in staff]
        if missing:
            raise serializers.ValidationError(f"Scheduled reports can only be sent to active staff accounts (not: {', '.join(missing)}).")
        return v

    def validate_next_run_at(self, v):
        if v <= timezone.now():
            raise serializers.ValidationError("Must be in the future.")
        return v
