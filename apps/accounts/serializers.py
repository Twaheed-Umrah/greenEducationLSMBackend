import re

from django.utils import timezone
from rest_framework import serializers

from apps.common.sanitize import clean_text

from .models import LoginHistory, Profile, TeacherDocument, TeacherProfile, User, UserSession

PASSWORD = dict(write_only=True, trim_whitespace=False, max_length=128, style={"input_type": "password"})
NOTIFICATION_CATEGORIES = {"account", "enrollment", "payment", "certificate", "progress", "course_review", "assignment", "assessment", "live_class",
                           "announcement", "support", "payout", "gamification"}
NOTIFICATION_CHANNELS = {"email", "sms", "whatsapp", "push"}


class TeacherApplicationSerializer(serializers.Serializer):
    headline = serializers.CharField(max_length=150, required=False, allow_blank=True)
    bio = serializers.CharField(max_length=3000, required=False, allow_blank=True)
    expertise = serializers.ListField(child=serializers.CharField(max_length=60), required=False, max_length=15)
    experience_years = serializers.IntegerField(min_value=0, max_value=70, required=False)
    qualifications = serializers.CharField(max_length=2000, required=False, allow_blank=True)


class RegisterSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["student", "teacher"], default="student")
    name = serializers.CharField(min_length=2, max_length=150)
    email = serializers.EmailField(max_length=254)
    mobile = serializers.CharField(max_length=20, required=False, allow_blank=True)
    password = serializers.CharField(**PASSWORD)
    accept_terms = serializers.BooleanField()
    accept_privacy = serializers.BooleanField()
    marketing = serializers.BooleanField(required=False, default=False)
    teacher = TeacherApplicationSerializer(required=False)

    def validate_name(self, v):
        v = clean_text(v)
        if len(v) < 2:
            raise serializers.ValidationError("Enter your full name.")
        return v

    def validate_mobile(self, v):
        if v and not re.fullmatch(r"\+?[0-9 \-]{8,20}", v):
            raise serializers.ValidationError("Enter a valid mobile number.")
        return v


class EmailCodeSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.CharField(max_length=10)


class EmailOnlySerializer(serializers.Serializer):
    email = serializers.EmailField()


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254, help_text="Email or verified mobile number")
    password = serializers.CharField(**PASSWORD)
    totp_code = serializers.CharField(max_length=20, required=False, allow_blank=True)
    captcha_token = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    remember_me = serializers.BooleanField(required=False, default=False)


class OTPRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254)


class OTPLoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254)
    code = serializers.CharField(max_length=10)
    totp_code = serializers.CharField(max_length=20, required=False, allow_blank=True)
    remember_me = serializers.BooleanField(required=False, default=False)


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField(max_length=4000)


class PasswordResetSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.CharField(max_length=10)
    new_password = serializers.CharField(**PASSWORD)


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(**PASSWORD)
    new_password = serializers.CharField(**PASSWORD)


class EmailChangeSerializer(serializers.Serializer):
    new_email = serializers.EmailField()
    password = serializers.CharField(**PASSWORD)


class EmailChangeConfirmSerializer(serializers.Serializer):
    new_email = serializers.EmailField()
    code = serializers.CharField(max_length=10)


class MobileSerializer(serializers.Serializer):
    mobile = serializers.CharField(max_length=20)


class MobileConfirmSerializer(MobileSerializer):
    code = serializers.CharField(max_length=10)


class CodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)


class Disable2FASerializer(serializers.Serializer):
    password = serializers.CharField(**PASSWORD)
    code = serializers.CharField(max_length=20)


class DeleteAccountSerializer(serializers.Serializer):
    password = serializers.CharField(**PASSWORD)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True)


class AcceptInvitationSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    name = serializers.CharField(min_length=2, max_length=150)
    password = serializers.CharField(**PASSWORD)


# ------------------------------------------------------------------ me
class MeSerializer(serializers.ModelSerializer):
    country = serializers.CharField(source="profile.country", read_only=True)
    avatar = serializers.SerializerMethodField()
    two_factor_enabled = serializers.SerializerMethodField()
    teacher_status = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "name", "email", "mobile", "role", "status", "email_verified_at", "mobile_verified_at", "country", "avatar", "two_factor_enabled",
                  "teacher_status", "permissions", "date_joined")
        read_only_fields = fields

    def get_avatar(self, u):
        p = getattr(u, "profile", None)
        return p.avatar.url if p and p.avatar else None

    def get_two_factor_enabled(self, u):
        return hasattr(u, "two_factor") and u.two_factor.confirmed_at is not None

    def get_teacher_status(self, u):
        tp = getattr(u, "teacher_profile", None)
        return tp.approval_status if tp else None

    def get_permissions(self, u):
        if not u.is_staff_role:
            return []
        from apps.rbac.services import permission_codes

        return sorted(permission_codes(u))


class ProfileSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=150, required=False)
    bio = serializers.CharField(max_length=500, required=False, allow_blank=True)
    country = serializers.RegexField(r"^[A-Za-z]{2}$", required=False, allow_blank=True)
    state = serializers.CharField(max_length=80, required=False, allow_blank=True)
    language = serializers.CharField(max_length=10, required=False)
    timezone = serializers.CharField(max_length=40, required=False)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    marketing_opt_in = serializers.BooleanField(required=False)
    notification_preferences = serializers.DictField(child=serializers.DictField(child=serializers.BooleanField()), required=False)

    def validate_name(self, v):
        return clean_text(v)

    def validate_bio(self, v):
        return clean_text(v)

    def validate_state(self, v):
        return clean_text(v)

    def validate_country(self, v):
        return v.upper()

    def validate_timezone(self, v):
        import zoneinfo

        try:
            zoneinfo.ZoneInfo(v)
        except Exception:
            raise serializers.ValidationError("Unknown time zone.")
        return v

    def validate_date_of_birth(self, v):
        if v and (v > timezone.localdate() or v.year < 1900):
            raise serializers.ValidationError("Enter a valid date of birth.")
        return v

    def validate_notification_preferences(self, v):
        for cat, chans in v.items():
            if cat not in NOTIFICATION_CATEGORIES:
                raise serializers.ValidationError(f"Unknown category '{cat}'.")
            bad = set(chans) - NOTIFICATION_CHANNELS
            if bad:
                raise serializers.ValidationError(f"Unknown channel(s) {sorted(bad)} (in-app notifications cannot be switched off).")
        return v

    def to_representation(self, user):
        p = user.profile
        return {"name": user.name, "bio": p.bio, "country": p.country, "state": p.state, "language": p.language, "timezone": p.timezone,
                "date_of_birth": p.date_of_birth, "marketing_opt_in": p.marketing_opt_in, "notification_preferences": p.notification_preferences}


class AvatarSerializer(serializers.Serializer):
    file = serializers.ImageField()


class SessionSerializer(serializers.ModelSerializer):
    current = serializers.SerializerMethodField()

    class Meta:
        model = UserSession
        fields = ("id", "device", "ip_address", "created_at", "last_seen_at", "expires_at", "current")

    def get_current(self, s):
        return s.pk == self.context.get("sid")


class LoginHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = LoginHistory
        fields = ("id", "success", "ip_address", "user_agent", "created_at")


# ------------------------------------------------------------------ teacher
_IFSC, _PAN, _GSTIN, _UPI = (re.compile(p) for p in (r"^[A-Z]{4}0[A-Z0-9]{6}$", r"^[A-Z]{5}[0-9]{4}[A-Z]$", r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$", r"^[\w.\-]{2,256}@[A-Za-z]{2,64}$"))


class TeacherProfileSerializer(serializers.ModelSerializer):
    """Bank/tax identifiers are write-only: responses expose only masked hints."""

    bank_account_number = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=18)
    bank_ifsc = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=11)
    pan = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=10)
    gstin = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=15)
    upi_id = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=100)
    bank = serializers.SerializerMethodField()
    commission_percent = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)

    class Meta:
        model = TeacherProfile
        fields = ("slug", "headline", "bio", "expertise", "experience_years", "qualifications", "website", "social_links", "approval_status", "approval_note",
                  "commission_percent", "bank_account_name", "bank_account_number", "bank_ifsc", "pan", "gstin", "upi_id", "bank")
        read_only_fields = ("slug", "approval_status", "approval_note")

    def get_bank(self, t):
        num = t.bank_account_number or ""
        return {"account_last4": num[-4:] if num else None, "ifsc_set": bool(t.bank_ifsc), "pan_set": bool(t.pan), "gstin_set": bool(t.gstin), "upi_set": bool(t.upi_id)}

    def _fmt(self, v, rx, label, upper=True):
        v = (v or "").strip()
        v = v.upper() if upper else v
        if v and not rx.match(v):
            raise serializers.ValidationError(f"Enter a valid {label}.")
        return v

    def validate_bank_account_number(self, v):
        v = (v or "").strip()
        if v and not re.fullmatch(r"\d{9,18}", v):
            raise serializers.ValidationError("Enter a valid account number.")
        return v

    def validate_bank_ifsc(self, v):
        return self._fmt(v, _IFSC, "IFSC")

    def validate_pan(self, v):
        return self._fmt(v, _PAN, "PAN")

    def validate_gstin(self, v):
        return self._fmt(v, _GSTIN, "GSTIN")

    def validate_upi_id(self, v):
        return self._fmt(v, _UPI, "UPI id", upper=False)

    def validate_bio(self, v):
        return clean_text(v)

    def validate_headline(self, v):
        return clean_text(v)

    def validate_expertise(self, v):
        if not isinstance(v, list) or len(v) > 15 or any(not isinstance(x, str) or len(x) > 60 for x in v):
            raise serializers.ValidationError("Provide up to 15 short items.")
        return [clean_text(x) for x in v]

    def validate_social_links(self, v):
        if not isinstance(v, dict) or len(v) > 8:
            raise serializers.ValidationError("Provide up to 8 links.")
        for k, url in v.items():
            if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")) or len(url) > 300:
                raise serializers.ValidationError(f"'{k}' must be an http(s) URL.")
        return v

    def validate_website(self, v):
        if v and not v.lower().startswith(("http://", "https://")):
            raise serializers.ValidationError("Only http(s) links are allowed.")
        return v


class TeacherDocumentSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    url = serializers.SerializerMethodField()

    class Meta:
        model = TeacherDocument
        fields = ("id", "kind", "file", "original_name", "status", "review_note", "created_at", "url")
        read_only_fields = ("original_name", "status", "review_note", "created_at")

    def get_url(self, d):
        from apps.common.uploads import signed_media_url

        req = self.context.get("request")
        return signed_media_url("teacher_document", d.pk, req.user.pk if req else 0)


class PublicTeacherSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="user.name")
    avatar = serializers.SerializerMethodField()

    class Meta:
        model = TeacherProfile
        fields = ("slug", "name", "avatar", "headline", "bio", "expertise", "experience_years", "website", "social_links")

    def get_avatar(self, t):
        p = getattr(t.user, "profile", None)
        return p.avatar.url if p and p.avatar else None
