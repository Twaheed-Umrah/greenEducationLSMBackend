from django.utils import timezone
from rest_framework import serializers

from .models import Enrollment
from .services import effective_access


def passthrough(name):
    """Documentation-only serializer for responses assembled as plain dicts (keeps the OpenAPI schema warning-free)."""
    return type(name, (serializers.Serializer,), {"to_representation": lambda self, instance: instance})


def display_status(e: Enrollment, now=None) -> str:
    """One label for the UI, derived from real data. Precedence: archived > expired > completed > in-progress > not-started."""
    if e.course.status == "archived":
        return "archived"
    if not effective_access(e):
        return "expired"
    if e.status == "completed":
        return "completed"
    return "in-progress" if (e.progress_percent > 0 or e.last_accessed_at) else "not-started"


def access_info(e: Enrollment, now=None) -> dict:
    now = now or timezone.now()
    active = effective_access(e)
    if e.expires_at is None:
        return {"lifetime": True, "active": active, "expires_at": None, "days_left": None, "label": "Lifetime access"}
    days = max(0, (e.expires_at - now).days) if active else 0
    label = "Access expired" if not active else ("Expires today" if days == 0 else f"{days} day{'s' if days != 1 else ''} left")
    return {"lifetime": False, "active": active, "expires_at": e.expires_at, "days_left": days, "label": label}


class MyCourseSerializer(serializers.ModelSerializer):
    enrollment_id = serializers.IntegerField(source="pk", read_only=True)
    course = serializers.SerializerMethodField()
    display_status = serializers.SerializerMethodField()
    access = serializers.SerializerMethodField()
    lessons_total = serializers.IntegerField(read_only=True)
    lessons_done = serializers.IntegerField(read_only=True)

    class Meta:
        model = Enrollment
        fields = ("enrollment_id", "course", "status", "display_status", "source", "progress_percent", "lessons_total", "lessons_done", "access",
                  "completed_at", "last_accessed_at", "last_lesson_id", "created_at")

    def get_course(self, e):
        c = e.course
        return {"id": c.pk, "slug": c.slug, "title": c.title, "thumbnail": c.thumbnail.url if c.thumbnail else None, "level": c.level,
                "duration_minutes": c.duration_minutes, "certificate_enabled": c.certificate_enabled, "status": c.status, "teacher": c.teacher.name}

    def get_display_status(self, e):
        return display_status(e)

    def get_access(self, e):
        return access_info(e)


class HeartbeatSerializer(serializers.Serializer):
    position_seconds = serializers.IntegerField(min_value=0, max_value=172800)
    speed = serializers.FloatField(min_value=0.25, max_value=4, required=False, default=1.0)
