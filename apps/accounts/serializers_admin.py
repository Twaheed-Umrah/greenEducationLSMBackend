from rest_framework import serializers

from apps.common.sanitize import clean_text

from .models import AccountDeletionRequest, TeacherDocument, TeacherInvitation, TeacherProfile, User


class AdminUserListSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "name", "email", "mobile", "role", "status", "email_verified_at", "mobile_verified_at", "date_joined", "last_login", "block_reason")


class AdminUserCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    mobile = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=["student", "teacher", "support", "sub_admin", "admin"], default="student")

    def validate_name(self, v):
        v = clean_text(v).strip()
        if not v:
            raise serializers.ValidationError("Name is required.")
        return v


class AdminUserUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    email = serializers.EmailField(max_length=254, required=False)
    mobile = serializers.CharField(max_length=20, required=False, allow_blank=True)

    def validate_name(self, v):
        v = clean_text(v).strip()
        if not v:
            raise serializers.ValidationError("Name cannot be empty.")
        return v


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class ImpersonateSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)


class VerifySerializer(serializers.Serializer):
    which = serializers.ChoiceField(choices=["email", "mobile"])


class AdminTeacherListSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source="user_id")
    name = serializers.CharField(source="user.name")
    email = serializers.CharField(source="user.email")
    status = serializers.CharField(source="user.status")
    courses = serializers.IntegerField(read_only=True, default=0)
    students = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = TeacherProfile
        fields = ("id", "name", "email", "status", "approval_status", "approval_note", "commission_percent", "approved_at", "courses", "students", "created_at")


class DocumentSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = TeacherDocument
        fields = ("id", "kind", "original_name", "status", "review_note", "reviewed_at", "created_at", "url")

    def get_url(self, d):
        from apps.common.uploads import signed_media_url

        return signed_media_url("teacher_document", d.pk, self.context["request"].user.pk)


class InvitationSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField()

    class Meta:
        model = TeacherInvitation
        fields = ("id", "email", "name", "commission_percent", "expires_at", "accepted_at", "revoked_at", "created_at", "status")

    def get_status(self, i):
        from django.utils import timezone

        return "accepted" if i.accepted_at else "revoked" if i.revoked_at else "expired" if i.expires_at < timezone.now() else "pending"


class InviteCreateSerializer(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    commission_percent = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False, allow_null=True)


class DeletionRequestSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()

    class Meta:
        model = AccountDeletionRequest
        fields = ("id", "user", "scheduled_for", "reason", "created_at")

    def get_user(self, r):
        return {"id": r.user_id, "name": r.user.name, "email": r.user.email}
