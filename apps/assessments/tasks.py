import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name="apps.assessments.tasks.auto_submit_overdue_attempts")
def auto_submit_overdue_attempts(batch=500):
    """Finalises in-progress attempts whose server-side deadline (plus grace) has passed. Safe to run concurrently and repeatedly."""
    from .models import Attempt
    from .quiz import system_submit

    cutoff = timezone.now() - timedelta(seconds=settings.QUIZ_GRACE_SECONDS)
    ids = list(Attempt.objects.filter(status="in_progress", deadline_at__lt=cutoff).order_by("deadline_at").values_list("pk", flat=True)[:batch])
    done = 0
    for pk in ids:
        try:
            done += bool(system_submit(pk))
        except Exception:
            logger.exception("auto-submit failed for attempt %s", pk)
    return done


@shared_task(name="apps.assessments.tasks.send_assignment_deadline_reminders")
def send_assignment_deadline_reminders(window_hours=24):
    """Reminds enrolled learners who have not submitted when their (extension-aware) deadline falls within the next `window_hours`.
    One reminder per learner per deadline: the notification dedupe key includes the deadline."""
    from django.db.models import Q

    from apps.engagement.notifications import notify
    from apps.enrollments.models import Enrollment
    from apps.enrollments.services import LIVE

    from .models import Assignment, AssignmentExtension, Submission

    now = timezone.now()
    horizon = now + timedelta(hours=window_hours)
    due_soon = Q(due_at__gt=now, due_at__lte=horizon) | Q(extensions__new_due_at__gt=now, extensions__new_due_at__lte=horizon)
    sent = 0
    for a in Assignment.objects.filter(due_soon, is_published=True, course__deleted_at__isnull=True, due_at__isnull=False).select_related("course").distinct():
        ext = dict(AssignmentExtension.objects.filter(assignment=a).values_list("user_id", "new_due_at"))
        submitted = set(Submission.objects.filter(assignment=a, status__in=["submitted", "late", "graded"]).values_list("user_id", flat=True))
        enrolled = (Enrollment.objects.filter(course_id=a.course_id, status__in=LIVE).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
                    .exclude(user_id__in=submitted).select_related("user"))
        for enr in enrolled:
            due = ext.get(enr.user_id, a.due_at)
            if not (now < due <= horizon) or enr.user.status != "active":
                continue
            try:
                if notify(enr.user, "assignment_due", {"assignment": a.title, "course": a.course.title, "due": due.strftime("%d %b %Y %H:%M %Z")},
                          dedupe_key=f"assignment_due:{a.pk}:{enr.user_id}:{due.isoformat()}"):
                    sent += 1
            except Exception:
                logger.exception("deadline reminder failed for assignment %s user %s", a.pk, enr.user_id)
    return sent


@shared_task(name="apps.assessments.tasks.check_plagiarism", bind=True, max_retries=2, default_retry_delay=120)
def check_plagiarism(self, submission_id):
    from .plagiarism import check_submission

    return check_submission(submission_id)
