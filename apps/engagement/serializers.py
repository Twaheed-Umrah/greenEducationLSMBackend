from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from apps.common.sanitize import clean_text

from . import services
from .models import (Announcement, Attendance, Badge, Broadcast, DeviceToken, LiveClass, Message, Notification, NotificationTemplate, PointsLedger, SupportTicket,
                     TicketAttachment, TicketReply)
from .notifications import DEFAULTS


def passthrough(name):
    return type(name, (serializers.Serializer,), {"to_representation": lambda self, instance: instance})


class NotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ("id", "category", "key", "title", "body", "data", "is_read", "read_at", "created_at")

    def get_is_read(self, n):
        return n.read_at is not None


class PreferencesSerializer(serializers.Serializer):
    """{category: {channel: bool}}. Unknown categories/channels are rejected, never silently stored."""

    def to_internal_value(self, data):
        categories = {d[0] for d in DEFAULTS.values()}
        if not isinstance(data, dict):
            raise serializers.ValidationError("Expected an object of {category: {channel: boolean}}.")
        out = {}
        for cat, chans in data.items():
            if cat not in categories:
                raise serializers.ValidationError({cat: "Unknown category."})
            if not isinstance(chans, dict):
                raise serializers.ValidationError({cat: "Expected {channel: boolean}."})
            for ch, v in chans.items():
                if ch not in ("email", "sms", "whatsapp", "push") or not isinstance(v, bool):
                    raise serializers.ValidationError({cat: f"Channel '{ch}' must be one of email/sms/whatsapp/push with a boolean value."})
            out[cat] = chans
        return out


class DeviceSerializer(serializers.ModelSerializer):
    token = serializers.CharField(max_length=300, min_length=8)

    class Meta:
        model = DeviceToken
        fields = ("id", "token", "platform", "created_at")
        extra_kwargs = {"token": {"validators": []}}


class AnnouncementSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = ("id", "course", "title", "body", "is_pinned", "audience", "publish_at", "notified_at", "status", "author", "created_at")
        read_only_fields = ("course", "notified_at", "created_at")

    def get_author(self, a):
        return a.author.name if a.author_id else None

    def get_status(self, a):
        return "sent" if a.notified_at else ("scheduled" if a.publish_at and a.publish_at > timezone.now() else "publishing")

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v[:200]

    def validate_body(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Body is required.")
        return v


class CourseAnnouncementSerializer(AnnouncementSerializer):
    class Meta(AnnouncementSerializer.Meta):
        read_only_fields = AnnouncementSerializer.Meta.read_only_fields + ("audience",)


class MessageSerializer(serializers.ModelSerializer):
    mine = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ("id", "sender", "recipient", "course", "body", "read_at", "created_at", "mine")

    def get_mine(self, m):
        return m.sender_id == self.context["request"].user.pk


class SendMessageSerializer(serializers.Serializer):
    recipient = serializers.IntegerField(min_value=1)
    course = serializers.IntegerField(min_value=1)
    body = serializers.CharField(max_length=3000)


class LiveClassSerializer(serializers.ModelSerializer):
    """Never includes join_url: the link is released only through the join endpoint."""
    course_title = serializers.CharField(source="course.title", read_only=True)
    has_recording = serializers.SerializerMethodField()

    class Meta:
        model = LiveClass
        fields = ("id", "course", "course_title", "title", "description", "start_at", "duration_minutes", "provider", "is_cancelled", "max_attendees", "has_recording", "recording_url")
        read_only_fields = ("course", "is_cancelled")

    def get_has_recording(self, c):
        return bool(c.recording_url)


class LiveClassStudentSerializer(LiveClassSerializer):
    join_available = serializers.SerializerMethodField()

    class Meta(LiveClassSerializer.Meta):
        fields = tuple(f for f in LiveClassSerializer.Meta.fields if f != "recording_url") + ("join_available",)

    def get_join_available(self, c):
        now = timezone.now()
        return not c.is_cancelled and c.start_at - services.JOIN_EARLY <= now <= c.start_at + timezone.timedelta(minutes=c.duration_minutes)


class LiveClassWriteSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=200)
    join_url = serializers.URLField(max_length=500, required=False)
    duration_minutes = serializers.IntegerField(min_value=5, max_value=720, default=60)
    max_attendees = serializers.IntegerField(min_value=1, max_value=100000, required=False, allow_null=True)
    repeat = serializers.DictField(write_only=True, required=False)

    class Meta:
        model = LiveClass
        fields = ("title", "description", "start_at", "duration_minutes", "provider", "join_url", "max_attendees", "recording_url", "repeat")

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v

    def validate_description(self, v):
        return clean_text(v)

    def validate_join_url(self, v):
        if not v.lower().startswith("https://"):
            raise serializers.ValidationError("Meeting links must use https.")
        return v

    def validate(self, a):
        creating = self.instance is None
        if creating:
            if a.get("start_at") is None:
                raise serializers.ValidationError({"start_at": "Start time is required."})
            if a["start_at"] <= timezone.now():
                raise serializers.ValidationError({"start_at": "Start time must be in the future."})
            a = self._resolve_link(a)
        elif "start_at" in a and a["start_at"] <= timezone.now() and a["start_at"] != self.instance.start_at:
            raise serializers.ValidationError({"start_at": "Start time must be in the future."})
        return a

    def _resolve_link(self, a):
        """Zoom/Meet links are supplied by the teacher (no provider API is called). Jitsi rooms can be generated when JITSI_BASE_URL is configured."""
        from django.conf import settings
        import secrets

        if not a.get("join_url"):
            base = getattr(settings, "JITSI_BASE_URL", "")
            if a.get("provider") == "jitsi" and base:
                a["join_url"] = f"{base.rstrip('/')}/lms-{secrets.token_urlsafe(12)}"
            else:
                raise serializers.ValidationError({"join_url": "Provide the meeting link (Jitsi rooms are generated only when JITSI_BASE_URL is configured)."})
        return a


class AttendanceSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()

    class Meta:
        model = Attendance
        fields = ("id", "user", "status", "joined_at")

    def get_user(self, a):
        return {"id": a.user_id, "name": a.user.name}


class BroadcastSerializer(serializers.ModelSerializer):
    channels = serializers.ListField(child=serializers.CharField(), allow_empty=False)
    audience = serializers.DictField(default=dict)

    class Meta:
        model = Broadcast
        fields = ("id", "title", "body", "channels", "audience", "status", "scheduled_at", "sent_at", "recipient_count", "created_at")
        read_only_fields = ("status", "sent_at", "recipient_count", "created_at")

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v[:200]

    def validate_body(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Body is required.")
        return v

    def validate_channels(self, v):
        return services.validate_channels(v)

    def validate_audience(self, v):
        if set(v) - {"role", "course"}:
            raise serializers.ValidationError("Audience may contain only 'role' and 'course'.")
        services.audience_queryset(v)  # raises on invalid role
        return v

    def validate_scheduled_at(self, v):
        if v and v <= timezone.now():
            raise serializers.ValidationError("Schedule a time in the future, or send now.")
        return v


class TemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationTemplate
        fields = ("id", "key", "channel", "language", "subject", "body", "is_active")

    def validate_key(self, v):
        if v not in DEFAULTS:
            raise serializers.ValidationError(f"Unknown notification key. Known keys: {sorted(DEFAULTS)}.")
        return v

    def validate(self, a):
        key = a.get("key") or self.instance.key
        for f in ("subject", "body"):
            if f in a:
                services.validate_template_text(a[f], key)
        return a


class AttachmentSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = TicketAttachment
        fields = ("id", "original_name", "size_bytes", "url")

    def get_url(self, a):
        from apps.common.uploads import signed_media_url

        return signed_media_url("ticket_attachment", a.pk, self.context["request"].user.pk)


class TicketReplySerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    attachments = AttachmentSerializer(many=True, read_only=True)

    class Meta:
        model = TicketReply
        fields = ("id", "author", "body", "is_internal", "attachments", "created_at")

    def get_author(self, r):
        return {"id": r.author_id, "name": r.author.name, "is_staff": r.author.role != "student" and r.author.role != "teacher"} if r.author_id else None


class TicketListSerializer(serializers.ModelSerializer):
    number = serializers.CharField(read_only=True)
    customer = serializers.SerializerMethodField()
    assigned_to = serializers.SerializerMethodField()

    class Meta:
        model = SupportTicket
        fields = ("id", "number", "subject", "category", "priority", "status", "customer", "assigned_to", "course", "order", "first_response_at", "closed_at", "created_at", "updated_at")

    def get_customer(self, t):
        return {"id": t.user_id, "name": t.user.name} if self.context.get("staff") else None

    def get_assigned_to(self, t):
        return {"id": t.assigned_to_id, "name": t.assigned_to.name} if t.assigned_to_id and self.context.get("staff") else None


class TicketCreateSerializer(serializers.Serializer):
    subject = serializers.CharField(max_length=200)
    body = serializers.CharField(max_length=5000)
    category = serializers.ChoiceField(choices=[c[0] for c in SupportTicket._meta.get_field("category").choices], default="other")
    priority = serializers.ChoiceField(choices=["low", "normal", "high"], default="normal")
    course = serializers.IntegerField(required=False, allow_null=True)
    order = serializers.IntegerField(required=False, allow_null=True)


class BadgeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Badge
        fields = ("id", "code", "name", "description", "points", "criteria", "is_active")

    def validate_criteria(self, v):
        if not isinstance(v, dict) or v.get("type") not in ("lessons", "courses", "streak"):
            raise serializers.ValidationError("criteria.type must be lessons, courses or streak.")
        return v
