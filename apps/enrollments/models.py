from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel

User = settings.AUTH_USER_MODEL


class Enrollment(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        COMPLETED = "completed"
        EXPIRED = "expired"
        REVOKED = "revoked"
        TRANSFERRED = "transferred"

    class Source(models.TextChoices):
        PURCHASE = "purchase"
        FREE = "free"
        GIFT = "gift"
        ADMIN = "admin"
        BULK = "bulk"
        TRANSFER = "transfer"

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="enrollments")
    course = models.ForeignKey("catalog.Course", on_delete=models.PROTECT, related_name="enrollments")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.FREE)
    order_item = models.ForeignKey("commerce.OrderItem", null=True, blank=True, on_delete=models.SET_NULL, related_name="enrollments")
    granted_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.CharField(max_length=300, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    course_version = models.PositiveIntegerField(default=1)
    rules_snapshot = models.JSONField(default=dict, blank=True)  # completion rules frozen at enrollment time
    progress_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))
    last_accessed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_lesson = models.ForeignKey("catalog.Lesson", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "course"], condition=Q(status__in=["active", "completed"]), name="one_live_enrollment_per_user_course"),
            models.UniqueConstraint(fields=["order_item"], condition=Q(order_item__isnull=False), name="one_enrollment_per_order_item"),
            models.CheckConstraint(condition=Q(progress_percent__gte=0) & Q(progress_percent__lte=100), name="enrollment_progress_0_100"),
        ]
        indexes = [models.Index(fields=["user", "status"]), models.Index(fields=["course", "status"])]


class EnrollmentEvent(models.Model):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="events")
    action = models.CharField(max_length=30)
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.CharField(max_length=300, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")


class LessonProgress(TimeStampedModel):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="lesson_progress")
    lesson = models.ForeignKey("catalog.Lesson", on_delete=models.CASCADE, related_name="progress")
    completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    watched_seconds = models.PositiveIntegerField(default=0)   # server-credited, never client-asserted
    position_seconds = models.PositiveIntegerField(default=0)  # resume point
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["enrollment", "lesson"], name="uniq_lesson_progress")]


class LearningActivity(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    course = models.ForeignKey("catalog.Course", on_delete=models.CASCADE, related_name="+")
    day = models.DateField(db_index=True)
    seconds = models.PositiveIntegerField(default=0)
    lessons_completed = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "course", "day"], name="uniq_learning_activity")]
