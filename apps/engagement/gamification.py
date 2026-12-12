"""Points, streaks and badges. Every award is idempotent via PointsLedger.key (unique), so retries never double-award."""
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Badge, PointsLedger, StreakState, UserBadge

logger = logging.getLogger(__name__)

POINTS = {"lesson": 10, "course": 100, "quiz_pass": 25, "daily": 5}

DEFAULT_BADGES = [
    ("first-lesson", "First Steps", "Completed your first lesson", 10, {"type": "lessons", "count": 1}),
    ("ten-lessons", "On a Roll", "Completed 10 lessons", 30, {"type": "lessons", "count": 10}),
    ("first-course", "Graduate", "Completed your first course", 50, {"type": "courses", "count": 1}),
    ("streak-7", "Week Streak", "Learned 7 days in a row", 40, {"type": "streak", "days": 7}),
    ("streak-30", "Month Streak", "Learned 30 days in a row", 150, {"type": "streak", "days": 30}),
]


def seed_badges():
    for code, name, desc, pts, crit in DEFAULT_BADGES:
        Badge.objects.get_or_create(code=code, defaults={"name": name, "description": desc, "points": pts, "criteria": crit})


def award_points(user, points: int, reason: str, key: str) -> bool:
    try:
        with transaction.atomic():
            PointsLedger.objects.create(user=user, points=points, reason=reason, key=key)
        return True
    except IntegrityError:
        return False


def _grant(user, badge: Badge):
    try:
        with transaction.atomic():
            UserBadge.objects.create(user=user, badge=badge)
    except IntegrityError:
        return
    award_points(user, badge.points, f"badge:{badge.code}", f"badge:{badge.code}:{user.pk}")
    from .notifications import notify

    notify(user, "badge_awarded", {"badge": badge.name}, dedupe_key=f"badge:{badge.code}")


def evaluate_badges(user):
    from apps.enrollments.models import Enrollment, LessonProgress

    have = set(UserBadge.objects.filter(user=user).values_list("badge__code", flat=True))
    lessons = courses = None
    streak = getattr(user, "streak", None)
    for b in Badge.objects.filter(is_active=True).exclude(code__in=have):
        c = b.criteria or {}
        t = c.get("type")
        if t == "lessons":
            lessons = LessonProgress.objects.filter(enrollment__user=user, completed=True).count() if lessons is None else lessons
            ok = lessons >= int(c.get("count", 1))
        elif t == "courses":
            courses = Enrollment.objects.filter(user=user, status="completed").count() if courses is None else courses
            ok = courses >= int(c.get("count", 1))
        elif t == "streak":
            ok = bool(streak and streak.longest >= int(c.get("days", 7)))
        else:
            ok = False
        if ok:
            _grant(user, b)


def on_learning_activity(user):
    """Called on any study activity: maintains the daily streak (one increment per calendar day)."""
    today = timezone.localdate()
    with transaction.atomic():
        s, _ = StreakState.objects.select_for_update().get_or_create(user=user)
        if s.last_active_date == today:
            return
        s.current = s.current + 1 if s.last_active_date == today - timedelta(days=1) else 1
        s.longest = max(s.longest, s.current)
        s.last_active_date = today
        s.save()
    award_points(user, POINTS["daily"], "daily_activity", f"daily:{user.pk}:{today}")
    evaluate_badges(user)


def on_lesson_completed(user, lesson, enrollment):
    award_points(user, POINTS["lesson"], "lesson_completed", f"lesson:{user.pk}:{lesson.pk}")
    evaluate_badges(user)


def on_course_completed(user, enrollment):
    award_points(user, POINTS["course"], "course_completed", f"course:{user.pk}:{enrollment.course_id}")
    evaluate_badges(user)


def reset_broken_streaks():
    """Daily job: a streak whose last active day is before yesterday is over."""
    cutoff = timezone.localdate() - timedelta(days=1)
    return StreakState.objects.filter(current__gt=0, last_active_date__lt=cutoff).update(current=0)
