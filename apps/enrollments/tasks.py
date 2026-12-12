from datetime import timedelta

from celery import shared_task
from django.utils import timezone


@shared_task(name="apps.enrollments.tasks.expire_enrollments")
def expire_enrollments():
    """Expires overdue enrollments, then reminds learners whose access ends within 3 days (once per enrollment)."""
    from apps.engagement.notifications import notify

    from . import services
    from .models import Enrollment

    expired = services.expire_due()
    soon = timezone.now() + timedelta(days=3)
    reminded = 0
    for e in Enrollment.objects.filter(status__in=services.LIVE, expires_at__gt=timezone.now(), expires_at__lte=soon).select_related("user", "course")[:1000]:
        if notify(e.user, "course_expiring", {"course": e.course.title, "expires": timezone.localtime(e.expires_at).strftime("%d %b %Y")}, dedupe_key=f"expiring:{e.pk}:{e.expires_at:%Y%m%d}"):
            reminded += 1
    return {"expired": expired, "reminded": reminded}
