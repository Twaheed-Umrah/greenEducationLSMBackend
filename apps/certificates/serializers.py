from rest_framework import serializers

from apps.common.sanitize import clean_text
from apps.common.uploads import signed_media_url

from . import services
from .models import Certificate, CertificateTemplate


class CertificateSerializer(serializers.ModelSerializer):
    pdf_url = serializers.SerializerMethodField()
    verify_url = serializers.SerializerMethodField()
    course = serializers.SerializerMethodField()

    class Meta:
        model = Certificate
        fields = ("id", "number", "status", "holder_name", "course", "course_title", "teacher_name", "completed_on", "score_percent", "issued_at",
                  "verification_code", "verify_url", "pdf_url", "revoked_at", "revoke_reason")

    def get_course(self, c):
        return {"id": c.course_id}

    def get_verify_url(self, c):
        return services.verify_url(c)

    def get_pdf_url(self, c):
        uid = self.context["request"].user.pk if self.context.get("request") else 0
        return signed_media_url("certificate", c.pk, uid) if c.status == "active" or self.context.get("staff") else None


class AdminCertificateSerializer(CertificateSerializer):
    user_email = serializers.EmailField(source="user.email", read_only=True)

    class Meta(CertificateSerializer.Meta):
        fields = CertificateSerializer.Meta.fields + ("user_email", "issued_by", "issue_reason", "reissue_of")


class VerificationSerializer(serializers.Serializer):
    valid = serializers.BooleanField()
    status = serializers.CharField()
    number = serializers.CharField()
    holder_name = serializers.CharField()
    course_title = serializers.CharField()
    issued_at = serializers.DateTimeField()
    completed_on = serializers.DateField()
    issuer = serializers.CharField()
    revoked_at = serializers.DateTimeField(allow_null=True)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)

    def validate_reason(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("A reason is required.")
        return v


class IssueSerializer(ReasonSerializer):
    enrollment_id = serializers.IntegerField(min_value=1)


class BulkIssueSerializer(ReasonSerializer):
    course_id = serializers.IntegerField(min_value=1)
    enrollment_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=1000)
    only_completed = serializers.BooleanField(default=True)


class TemplateSerializer(serializers.ModelSerializer):
    accent_color = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$")

    class Meta:
        model = CertificateTemplate
        fields = ("id", "name", "course", "heading", "body_text", "signer_name", "signer_title", "accent_color", "is_default", "is_active")

    def validate(self, attrs):
        if attrs.get("is_default") and attrs.get("course"):
            raise serializers.ValidationError("A course-specific template cannot be the default.")
        for k in ("name", "heading", "body_text", "signer_name", "signer_title"):
            if k in attrs:
                attrs[k] = clean_text(attrs[k])
        return attrs
