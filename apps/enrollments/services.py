"""Enrollment lifecycle. `enroll` is idempotent (per order line and per live user+course) and safe under concurrency."""
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.catalog.models import Course
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, ServiceError

from .models import Enrollment, EnrollmentEvent, LessonProgress

logger = logging.getLogger(__name__)
LIVE = ("active", "completed")


def build_rules_snapshot(course: Course) -> dict:
    return {"min_progress": course.completion_min_progress, "min_quiz_percent": course.completion_min_quiz_percent,
            "require_assignments": course.completion_require_assignments, "require_final_exam": course.completion_require_final_exam,
            "certificate_enabled": course.certificate_enabled, "course_version": course.version}


def _expiry(course: Course):
    return timezone.now() + timedelta(days=course.validity_days) if course.validity_days else None


def _event(enr, action, actor=None, reason="", **meta):
    EnrollmentEvent.objects.create(enrollment=enr, action=action, actor=actor, reason=(reason or "")[:300], meta=meta)


@transaction.atomic
def enroll(user, course: Course, source: str, *, actor=None, reason="", expires_at=None, order_item=None, allow_unpublished=False):
    """Returns (enrollment, created)."""
    if user.status != "active":
        raise ServiceError("This account cannot be enrolled.", "user_inactive", 409)
    if course.deleted_at or (course.status != "published" and not allow_unpublished):
        raise ServiceError("This course is not available for enrollment.", "course_unavailable", 409)
    if course.teacher_id == user.pk and source in ("purchase", "free", "gift"):
        raise ServiceError("You cannot enroll in your own course.", "own_course", 409)
    if order_item is not None:  # idempotent per order line
        existing = Enrollment.objects.filter(order_item=order_item).first()
        if existing:
            return existing, False
    existing = Enrollment.objects.select_for_update().filter(user=user, course=course, status__in=LIVE).first()
    if existing:
        return existing, False
    try:
        with transaction.atomic():  # savepoint: a unique violation must not poison the outer transaction
            enr = Enrollment.objects.create(user=user, course=course, source=source, order_item=order_item, granted_by=actor, reason=(reason or "")[:300],
                                            expires_at=expires_at if expires_at is not None else _expiry(course), rules_snapshot=build_rules_snapshot(course),
                                            course_version=course.version)
    except IntegrityError:
        existing = Enrollment.objects.filter(user=user, course=course, status__in=LIVE).first()
        if existing:
            return existing, False
        raise
    Course.objects.filter(pk=course.pk).update(enrolled_count=F("enrolled_count") + 1)
    _event(enr, "enrolled", actor, reason, source=source)
    return enr, True


def effective_access(enr: Enrollment) -> bool:
    return enr.status in LIVE and (enr.expires_at is None or enr.expires_at > timezone.now())


def has_access(user, course) -> bool:
    if not user or not getattr(user, "pk", None):
        return False
    enr = Enrollment.objects.filter(user=user, course=course, status__in=LIVE).first()
    return bool(enr and effective_access(enr))


@transaction.atomic
def extend_access(actor, enrollment: Enrollment, *, days=None, until=None, reason=""):
    if not reason:
        raise ServiceError("A reason is required.", "reason_required")
    enr = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    if enr.status not in ("active", "completed", "expired"):
        raise Conflict("This enrollment cannot be extended.", "invalid_state")
    if until is None and not days:
        raise ServiceError("Provide days or an end date.", "invalid_extension")
    base = max(enr.expires_at or timezone.now(), timezone.now())
    enr.expires_at = until or (base + timedelta(days=int(days)))
    if enr.status == "expired":
        enr.status = "completed" if enr.completed_at else "active"
    enr.save(update_fields=["expires_at", "status", "updated_at"])
    _event(enr, "extended", actor, reason, until=str(enr.expires_at))
    log_action(actor, "enrollment.extend", enr, reason=reason, until=enr.expires_at)
    return enr


@transaction.atomic
def revoke(actor, enrollment: Enrollment, *, reason="", status="revoked"):
    enr = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    if enr.status in ("revoked", "transferred"):
        return enr
    enr.status = status
    enr.save(update_fields=["status", "updated_at"])
    _event(enr, status, actor, reason)
    log_action(actor, f"enrollment.{status}", enr, reason=reason)
    return enr


@transaction.atomic
def transfer(actor, enrollment: Enrollment, to_user, reason: str):
    if not reason:
        raise ServiceError("A reason is required.", "reason_required")
    old = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    if old.status not in LIVE:
        raise Conflict("Only live enrollments can be transferred.", "invalid_state")
    if old.user_id == to_user.pk:
        raise ServiceError("Choose a different user.", "same_user")
    if Enrollment.objects.filter(user=to_user, course=old.course, status__in=LIVE).exists():
        raise Conflict("The recipient is already enrolled.", "already_enrolled")
    old.status = "transferred"
    old.save(update_fields=["status", "updated_at"])
    new = Enrollment.objects.create(user=to_user, course=old.course, source="transfer", granted_by=actor, reason=reason[:300], expires_at=old.expires_at,
                                    rules_snapshot=old.rules_snapshot, course_version=old.course_version, progress_percent=old.progress_percent, completed_at=old.completed_at,
                                    status="completed" if old.completed_at else "active")
    LessonProgress.objects.bulk_create([LessonProgress(enrollment=new, lesson_id=p.lesson_id, completed=p.completed, completed_at=p.completed_at, watched_seconds=p.watched_seconds,
                                                       position_seconds=p.position_seconds) for p in old.lesson_progress.all()])
    _event(old, "transferred_out", actor, reason, to=to_user.pk)
    _event(new, "transferred_in", actor, reason, frm=old.user_id)
    log_action(actor, "enrollment.transfer", old, to=to_user.pk, reason=reason)
    return new


def expire_due() -> int:
    n = 0
    for e in Enrollment.objects.filter(status__in=LIVE, expires_at__lt=timezone.now())[:1000]:
        e.status = "expired"
        e.save(update_fields=["status", "updated_at"])
        _event(e, "expired")
        n += 1
    return n
