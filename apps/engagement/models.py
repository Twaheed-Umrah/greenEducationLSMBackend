from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel
from apps.common.uploads import private_storage

User = settings.AUTH_USER_MODEL


# ------------------------------------------------------------------ notifications
class NotificationTemplate(TimeStampedModel):
    """Admin override of a code-default template. Missing rows fall back to engagement.notifications.DEFAULTS."""

    key = models.CharField(max_length=60)
    channel = models.CharField(max_length=10, choices=[("in_app", "In-app"), ("email", "Email"), ("sms", "SMS"), ("whatsapp", "WhatsApp"), ("push", "Push")])
    language = models.CharField(max_length=8, default="en")
    subject = models.CharField(max_length=200)
    body = models.TextField()
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "channel", "language"], name="uniq_notification_template")]


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    category = models.CharField(max_length=30, db_index=True)
    key = models.CharField(max_length=60)
    title = models.CharField(max_length=200)
    body = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    dedupe_key = models.CharField(max_length=120, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [models.Index(fields=["user", "read_at", "-created_at"])]
        constraints = [models.UniqueConstraint(fields=["user", "dedupe_key"], condition=~Q(dedupe_key=""), name="uniq_notification_dedupe")]


class DeliveryLog(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending"
        SENT = "sent"
        FAILED = "failed"
        SKIPPED = "skipped"

    notification = models.ForeignKey(Notification, on_delete=models.CASCADE, related_name="deliveries")
    channel = models.CharField(max_length=10)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    retryable = models.BooleanField(default=True)
    error = models.CharField(max_length=300, blank=True)
    provider_ref = models.CharField(max_length=120, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)


class DeviceToken(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="device_tokens")
    token = models.CharField(max_length=300, unique=True)
    platform = models.CharField(max_length=10, choices=[("android", "Android"), ("ios", "iOS"), ("web", "Web")])


class Broadcast(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        SCHEDULED = "scheduled"
        SENDING = "sending"
        SENT = "sent"
        FAILED = "failed"

    title = models.CharField(max_length=200)
    body = models.TextField()
    channels = models.JSONField(default=list)           # subset of in_app/email/sms/whatsapp/push
    audience = models.JSONField(default=dict)           # {"role": "student"|"teacher"|"all", "course": id?, "min_progress": n?}
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")


# ------------------------------------------------------------------ learner tools
class Note(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notes")
    lesson = models.ForeignKey("catalog.Lesson", on_delete=models.CASCADE, related_name="notes")
    content = models.TextField(max_length=5000)
    position_seconds = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("position_seconds", "id")
        indexes = [models.Index(fields=["user", "lesson"])]


class Bookmark(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bookmarks")
    lesson = models.ForeignKey("catalog.Lesson", on_delete=models.CASCADE, related_name="bookmarks")
    position_seconds = models.PositiveIntegerField(default=0)
    label = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ("lesson_id", "position_seconds")
        constraints = [models.UniqueConstraint(fields=["user", "lesson", "position_seconds"], name="uniq_bookmark")]


class Highlight(TimeStampedModel):
    """A passage the learner highlighted in a text/document lesson. `anchor` locates it (offsets or page+rects) and is opaque to the server."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="highlights")
    lesson = models.ForeignKey("catalog.Lesson", on_delete=models.CASCADE, related_name="highlights")
    text = models.CharField(max_length=1000)
    note = models.CharField(max_length=500, blank=True)
    color = models.CharField(max_length=10, default="yellow")
    anchor = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("lesson_id", "id")
        indexes = [models.Index(fields=["user", "lesson"])]


class LearnerGoal(TimeStampedModel):
    """Per-learner study goal and reminder preference (one row per user)."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="learner_goal")
    daily_minutes = models.PositiveSmallIntegerField(default=30)
    reminders_enabled = models.BooleanField(default=False)
    reminder_time = models.TimeField(null=True, blank=True)


class Discussion(TimeStampedModel):
    course = models.ForeignKey("catalog.Course", on_delete=models.CASCADE, related_name="discussions")
    lesson = models.ForeignKey("catalog.Lesson", null=True, blank=True, on_delete=models.SET_NULL, related_name="discussions")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="discussions")
    title = models.CharField(max_length=200)
    body = models.TextField(max_length=5000)
    is_pinned = models.BooleanField(default=False)
    is_resolved = models.BooleanField(default=False)
    is_hidden = models.BooleanField(default=False, db_index=True)
    upvote_count = models.PositiveIntegerField(default=0)
    reply_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("-is_pinned", "-created_at")
        indexes = [models.Index(fields=["course", "is_hidden", "-created_at"])]


class Reply(TimeStampedModel):
    discussion = models.ForeignKey(Discussion, on_delete=models.CASCADE, related_name="replies")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="discussion_replies")
    body = models.TextField(max_length=5000)
    is_answer = models.BooleanField(default=False)
    is_hidden = models.BooleanField(default=False)
    upvote_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("-is_answer", "created_at")


class Upvote(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    discussion = models.ForeignKey(Discussion, null=True, blank=True, on_delete=models.CASCADE, related_name="upvotes")
    reply = models.ForeignKey(Reply, null=True, blank=True, on_delete=models.CASCADE, related_name="upvotes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(Q(discussion__isnull=False) & Q(reply__isnull=True)) | (Q(discussion__isnull=True) & Q(reply__isnull=False)), name="upvote_one_target"),
            models.UniqueConstraint(fields=["user", "discussion"], condition=Q(discussion__isnull=False), name="uniq_upvote_discussion"),
            models.UniqueConstraint(fields=["user", "reply"], condition=Q(reply__isnull=False), name="uniq_upvote_reply"),
        ]


class ContentReport(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open"
        DISMISSED = "dismissed"
        ACTIONED = "actioned"

    reporter = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    discussion = models.ForeignKey(Discussion, null=True, blank=True, on_delete=models.CASCADE, related_name="reports")
    reply = models.ForeignKey(Reply, null=True, blank=True, on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField(max_length=20, choices=[("spam", "Spam"), ("abuse", "Abuse"), ("off_topic", "Off topic"), ("other", "Other")])
    details = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    resolved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(Q(discussion__isnull=False) & Q(reply__isnull=True)) | (Q(discussion__isnull=True) & Q(reply__isnull=False)), name="report_one_target"),
            models.UniqueConstraint(fields=["reporter", "discussion"], condition=Q(discussion__isnull=False), name="uniq_report_discussion"),
            models.UniqueConstraint(fields=["reporter", "reply"], condition=Q(reply__isnull=False), name="uniq_report_reply"),
        ]


# ------------------------------------------------------------------ communication
class Announcement(TimeStampedModel):
    """course=None means platform-wide (admin only)."""

    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.CASCADE, related_name="announcements")
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    title = models.CharField(max_length=200)
    body = models.TextField(max_length=5000)
    is_pinned = models.BooleanField(default=False)
    audience = models.CharField(max_length=10, choices=[("all", "All"), ("students", "Students"), ("teachers", "Teachers")], default="all")
    publish_at = models.DateTimeField(null=True, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-is_pinned", "-created_at")


class Message(TimeStampedModel):
    """Direct message between a student and a teacher of a course they are enrolled in (enforced by the service)."""

    sender = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sent_messages")
    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name="received_messages")
    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.SET_NULL, related_name="messages")
    body = models.TextField(max_length=3000)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at", "id")
        indexes = [models.Index(fields=["recipient", "read_at"]), models.Index(fields=["sender", "recipient", "created_at"])]


class LiveClass(TimeStampedModel):
    class Provider(models.TextChoices):
        ZOOM = "zoom"
        MEET = "meet"
        JITSI = "jitsi"
        OTHER = "other"

    course = models.ForeignKey("catalog.Course", on_delete=models.CASCADE, related_name="live_classes")
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    title = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    start_at = models.DateTimeField(db_index=True)
    duration_minutes = models.PositiveSmallIntegerField(default=60)
    provider = models.CharField(max_length=6, choices=Provider.choices, default=Provider.OTHER)
    join_url = models.URLField(max_length=500)   # teacher-supplied; revealed only to enrolled learners (no provider API is called)
    recording_url = models.URLField(max_length=500, blank=True)
    is_cancelled = models.BooleanField(default=False)
    reminder_sent = models.BooleanField(default=False)
    max_attendees = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ("start_at",)
        constraints = [models.CheckConstraint(condition=Q(duration_minutes__gte=5), name="live_class_min_duration")]


class Attendance(TimeStampedModel):
    class Status(models.TextChoices):
        PRESENT = "present"
        LATE = "late"
        ABSENT = "absent"

    live_class = models.ForeignKey(LiveClass, on_delete=models.CASCADE, related_name="attendance")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="attendance")
    status = models.CharField(max_length=7, choices=Status.choices, default=Status.PRESENT)
    joined_at = models.DateTimeField(null=True, blank=True)
    marked_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["live_class", "user"], name="uniq_attendance")]


# ------------------------------------------------------------------ support
class SupportTicket(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open"
        PENDING = "pending"        # waiting for the customer
        RESOLVED = "resolved"
        CLOSED = "closed"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tickets")
    subject = models.CharField(max_length=200)
    category = models.CharField(max_length=15, choices=[("payment", "Payment"), ("course", "Course"), ("technical", "Technical"), ("account", "Account"), ("other", "Other")], default="other")
    priority = models.CharField(max_length=6, choices=[("low", "Low"), ("normal", "Normal"), ("high", "High")], default="normal")
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.OPEN, db_index=True)
    assigned_to = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_tickets")
    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    order = models.ForeignKey("commerce.Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    first_response_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-updated_at",)

    @property
    def number(self) -> str:
        return f"T-{self.pk:06d}"


class TicketReply(TimeStampedModel):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name="replies")
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    body = models.TextField(max_length=5000)
    is_internal = models.BooleanField(default=False)   # staff-only note, never shown to the customer

    class Meta:
        ordering = ("created_at", "id")


class TicketAttachment(TimeStampedModel):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name="attachments")
    reply = models.ForeignKey(TicketReply, null=True, blank=True, on_delete=models.CASCADE, related_name="attachments")
    uploaded_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    file = models.FileField(upload_to="tickets/", storage=private_storage)
    original_name = models.CharField(max_length=200)
    size_bytes = models.PositiveBigIntegerField(default=0)


# ------------------------------------------------------------------ gamification
class Badge(TimeStampedModel):
    code = models.SlugField(max_length=60, unique=True)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, blank=True)
    points = models.PositiveIntegerField(default=0)
    criteria = models.JSONField(default=dict)
    is_active = models.BooleanField(default=True)


class UserBadge(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="badges")
    badge = models.ForeignKey(Badge, on_delete=models.CASCADE, related_name="awards")
    awarded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "badge"], name="uniq_user_badge")]


class PointsLedger(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="points_ledger")
    points = models.IntegerField()
    reason = models.CharField(max_length=60)
    key = models.CharField(max_length=120, unique=True)   # idempotency key: an event can only ever award once
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["user", "-created_at"])]


class StreakState(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="streak")
    current = models.PositiveIntegerField(default=0)
    longest = models.PositiveIntegerField(default=0)
    last_active_date = models.DateField(null=True, blank=True)
