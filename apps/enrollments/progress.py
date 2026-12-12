"""Learning progress. Watch time is credited by the SERVER from heartbeat timing (capped at HEARTBEAT_MAX_SPEED x wall clock), so a client
cannot complete a video by asserting a position. Drip and prerequisite locks are enforced here, not just displayed."""
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from apps.catalog.models import Lesson
from apps.common.exceptions import Conflict, ServiceError

from .models import Enrollment, LearningActivity, LessonProgress
from .services import effective_access

logger = logging.getLogger(__name__)


def active_lessons(course):
    return Lesson.objects.filter(section__course=course, section__is_active=True, is_active=True)


def lesson_lock(enrollment: Enrollment, lesson: Lesson, done: set | None = None):
    """Returns None when open, else {"reason": "drip"|"prerequisite", ...}. Pass `done` (completed lesson ids) to avoid a query per lesson."""
    if lesson.drip_days:
        opens = enrollment.created_at + timedelta(days=lesson.drip_days)
        if opens > timezone.now():
            return {"reason": "drip", "opens_at": opens}
    if lesson.prerequisite_id:
        met = (lesson.prerequisite_id in done) if done is not None else LessonProgress.objects.filter(
            enrollment=enrollment, lesson_id=lesson.prerequisite_id, completed=True).exists()
        if not met:
            return {"reason": "prerequisite", "lesson_id": lesson.prerequisite_id}
    return None


def lock_in_memory(enrollment: Enrollment, lesson: Lesson, completed_ids: set, now=None):
    """Same rule as `lesson_lock` but evaluated against an already-loaded set of completed lesson ids (no query per lesson: used by outlines)."""
    now = now or timezone.now()
    if lesson.drip_days:
        opens = enrollment.created_at + timedelta(days=lesson.drip_days)
        if opens > now:
            return {"reason": "drip", "opens_at": opens}
    if lesson.prerequisite_id and lesson.prerequisite_id not in completed_ids:
        return {"reason": "prerequisite", "lesson_id": lesson.prerequisite_id}
    return None


def _check_access(enrollment: Enrollment, lesson: Lesson):
    if not effective_access(enrollment):
        raise ServiceError("Your access to this course has ended.", "access_expired", 403)
    if lesson.section.course_id != enrollment.course_id or not lesson.is_active or not lesson.section.is_active:
        raise ServiceError("Lesson not found.", "not_found", 404)
    lock = lesson_lock(enrollment, lesson)
    if lock:
        raise ServiceError("This lesson is locked.", "lesson_locked", 403, {k: str(v) for k, v in lock.items()})


check_access = _check_access  # public alias: entitlement + lock check used by the learning APIs


def _touch_activity(enrollment, seconds=0, lessons=0):
    day = timezone.localdate()
    obj, _ = LearningActivity.objects.get_or_create(user_id=enrollment.user_id, course_id=enrollment.course_id, day=day)
    LearningActivity.objects.filter(pk=obj.pk).update(seconds=F("seconds") + seconds, lessons_completed=F("lessons_completed") + lessons)


def heartbeat(enrollment: Enrollment, lesson: Lesson, position_seconds: int, *, speed: float = 1.0) -> LessonProgress:
    """Called by the player every ~10-30s while playing."""
    _check_access(enrollment, lesson)
    now = timezone.now()
    min_gap = settings.HEARTBEAT_MIN_INTERVAL_SECONDS
    with transaction.atomic():
        lp, _ = LessonProgress.objects.select_for_update().get_or_create(enrollment=enrollment, lesson=lesson)
        credited = 0
        if lp.last_heartbeat_at:
            wall = (now - lp.last_heartbeat_at).total_seconds()
            if wall < min_gap:
                return lp  # too frequent: ignore (anti-abuse), no credit
            cap = wall * min(float(speed or 1), float(settings.HEARTBEAT_MAX_SPEED))
            moved = position_seconds - lp.position_seconds
            credited = int(max(0, min(moved, cap, 120)))  # forward movement only, bounded by plausible playback, max 2 min per beat
        if lesson.duration_seconds:
            position_seconds = min(position_seconds, lesson.duration_seconds)
        lp.position_seconds = max(0, position_seconds)
        lp.watched_seconds = min(lp.watched_seconds + credited, lesson.duration_seconds or lp.watched_seconds + credited)
        lp.last_heartbeat_at = now
        lp.save()
        Enrollment.objects.filter(pk=enrollment.pk).update(last_accessed_at=now, last_lesson=lesson)
        if credited:
            _touch_activity(enrollment, credited)
        _gamify_activity(enrollment)
        threshold = lesson.min_watch_percent or settings.VIDEO_COMPLETION_THRESHOLD_PERCENT
        if (lesson.type == "video" and lesson.completion_mode == "auto" and lesson.duration_seconds and not lp.completed
                and lp.watched_seconds * 100 >= lesson.duration_seconds * threshold):
            _complete(enrollment, lesson, lp)
    return lp


def mark_complete(enrollment: Enrollment, lesson: Lesson) -> LessonProgress:
    """Learner-initiated completion. Videos in auto mode and assessment lessons cannot be completed by assertion."""
    _check_access(enrollment, lesson)
    if lesson.completion_mode == "assessment" or lesson.type in ("quiz", "assignment"):
        raise ServiceError("This lesson is completed by passing its assessment.", "assessment_required", 409)
    if lesson.type == "video" and lesson.completion_mode == "auto":
        raise ServiceError("Keep watching: this video completes automatically when you have watched enough of it.", "watch_required", 409)
    with transaction.atomic():
        lp, _ = LessonProgress.objects.select_for_update().get_or_create(enrollment=enrollment, lesson=lesson)
        if not lp.completed:
            _complete(enrollment, lesson, lp)
        else:
            lp.refresh_from_db()
    return lp


def _complete(enrollment, lesson, lp):
    lp.completed, lp.completed_at = True, timezone.now()
    lp.save(update_fields=["completed", "completed_at", "updated_at"])
    _touch_activity(enrollment, 0, 1)
    recalc(enrollment)
    try:
        from apps.engagement.gamification import on_lesson_completed

        on_lesson_completed(enrollment.user, lesson, enrollment)
    except Exception:
        logger.exception("gamification hook failed")
    evaluate_completion(enrollment)


def _gamify_activity(enrollment):
    try:
        from apps.engagement.gamification import on_learning_activity

        on_learning_activity(enrollment.user)
    except Exception:
        logger.exception("streak hook failed")


def on_assessment_passed(user, *, quiz=None, assignment=None):
    """Completes lessons linked to a passed quiz / graded assignment for the user's live enrollment."""
    lessons = Lesson.objects.filter(is_active=True, section__is_active=True)
    lessons = lessons.filter(quiz=quiz) if quiz else lessons.filter(assignment=assignment)
    for lesson in lessons.select_related("section"):
        enr = Enrollment.objects.filter(user=user, course_id=lesson.section.course_id, status__in=("active", "completed")).first()
        if not enr or not effective_access(enr):
            continue
        with transaction.atomic():
            lp, _ = LessonProgress.objects.select_for_update().get_or_create(enrollment=enr, lesson=lesson)
            if not lp.completed:
                _complete(enr, lesson, lp)
    # even when no lesson is linked, passing may satisfy the course completion rules
    course_id = (quiz.course_id if quiz else assignment.course_id)
    enr = Enrollment.objects.filter(user=user, course_id=course_id, status__in=("active", "completed")).first()
    if enr:
        evaluate_completion(enr)


def recalc(enrollment: Enrollment) -> Decimal:
    """Progress = completed mandatory lessons / mandatory lessons currently visible. Hidden (soft-deleted) lessons never reduce progress."""
    mand = list(active_lessons(enrollment.course).filter(is_mandatory=True).values_list("pk", flat=True))
    if not mand:
        pct = Decimal("0")
    else:
        done = LessonProgress.objects.filter(enrollment=enrollment, lesson_id__in=mand, completed=True).count()
        pct = (Decimal(done) * 100 / Decimal(len(mand))).quantize(Decimal("0.01"))
    Enrollment.objects.filter(pk=enrollment.pk).update(progress_percent=pct)
    enrollment.progress_percent = pct
    return pct


def _quiz_rules_met(enrollment, rules) -> bool:
    from apps.assessments.models import Attempt, Quiz

    quizzes = Quiz.objects.filter(course_id=enrollment.course_id, is_published=True)
    regular = quizzes.filter(kind="quiz")
    need = rules.get("min_quiz_percent", 0)
    if need and regular.exists():
        best = []
        for q in regular:
            a = Attempt.objects.filter(quiz=q, user_id=enrollment.user_id, status__in=["graded", "submitted", "auto_submitted"], percent__isnull=False).order_by("-percent").first()
            best.append(a.percent if a else Decimal("0"))
        if sum(best) / len(best) < need:
            return False
    if rules.get("require_final_exam"):
        finals = quizzes.filter(kind="final_exam")
        for q in finals:
            if not Attempt.objects.filter(quiz=q, user_id=enrollment.user_id, passed=True).exists():
                return False
    return True


def _assignments_met(enrollment) -> bool:
    from apps.assessments.models import Assignment, Submission

    for a in Assignment.objects.filter(course_id=enrollment.course_id, is_published=True):
        qs = Submission.objects.filter(assignment=a, user_id=enrollment.user_id, marks__isnull=False)
        if not qs.exists():
            return False
        if a.pass_marks is not None and not qs.filter(marks__gte=a.pass_marks).exists():
            return False
    return True


def evaluate_completion(enrollment: Enrollment) -> bool:
    """Marks the enrollment completed when the FROZEN rules are met, and triggers certificate auto-issue exactly once."""
    enrollment.refresh_from_db()
    if enrollment.completed_at or enrollment.status not in ("active",):
        return bool(enrollment.completed_at)
    rules = enrollment.rules_snapshot or {}
    if enrollment.progress_percent < Decimal(str(rules.get("min_progress", 100))):
        return False
    if not _quiz_rules_met(enrollment, rules):
        return False
    if rules.get("require_assignments") and not _assignments_met(enrollment):
        return False
    with transaction.atomic():
        e = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
        if e.completed_at:
            return True
        e.completed_at, e.status = timezone.now(), "completed"
        e.save(update_fields=["completed_at", "status", "updated_at"])
    try:
        from apps.engagement.gamification import on_course_completed
        from apps.engagement.notifications import notify

        on_course_completed(e.user, e)
        notify(e.user, "course_completed", {"course": e.course.title}, dedupe_key=f"completed:{e.pk}")
    except Exception:
        logger.exception("completion hooks failed")
    if rules.get("certificate_enabled", True):
        try:
            from apps.certificates import services as certs

            certs.auto_issue(e)
        except Exception:
            logger.exception("certificate auto-issue failed for enrollment %s", e.pk)
    return True


def section_progress(enrollment: Enrollment) -> list[dict]:
    done = set(LessonProgress.objects.filter(enrollment=enrollment, completed=True).values_list("lesson_id", flat=True))
    out = []
    for s in enrollment.course.sections.filter(is_active=True):
        ids = list(s.lessons.filter(is_active=True).values_list("pk", flat=True))
        out.append({"section_id": s.pk, "title": s.title, "lessons": len(ids), "completed": len([i for i in ids if i in done]),
                    "percent": round(100 * len([i for i in ids if i in done]) / len(ids), 2) if ids else 0})
    return out
