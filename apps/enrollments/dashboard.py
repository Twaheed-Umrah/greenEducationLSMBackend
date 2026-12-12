"""Student dashboard. Every number comes from the database; nothing is hard-coded or estimated."""
from datetime import timedelta

from django.db.models import Case, Count, F, IntegerField, Q, Sum, Value, When
from django.utils import timezone

from apps.assessments.models import Assignment, AttemptAnswer, Quiz, Submission
from apps.catalog.models import Course
from apps.certificates.models import Certificate
from apps.engagement.models import Announcement, LearnerGoal, LiveClass, Notification, PointsLedger, UserBadge

from .models import Enrollment, LearningActivity

LIVE = ("active", "completed")
DEFAULT_GOAL_MINUTES = 30


def goal_minutes(user) -> int:
    g = LearnerGoal.objects.filter(user=user).values_list("daily_minutes", flat=True).first()
    return g if g is not None else DEFAULT_GOAL_MINUTES


def minutes_on(user, day) -> int:
    return (LearningActivity.objects.filter(user=user, day=day).aggregate(s=Sum("seconds"))["s"] or 0) // 60


def topic_strengths(user, min_answers=3):
    """Accuracy per question topic over graded quiz answers. strengths >= 75%, weak < 50%, only with enough evidence."""
    rows = (AttemptAnswer.objects.filter(attempt_question__attempt__user=user, is_correct__isnull=False, attempt_question__question__isnull=False)
            .exclude(attempt_question__question__topic="")
            .values(topic=F("attempt_question__question__topic")).annotate(total=Count("id"), correct=Count("id", filter=Q(is_correct=True))))
    out = [{"topic": r["topic"], "answered": r["total"], "accuracy": round(100 * r["correct"] / r["total"], 1)} for r in rows if r["total"] >= min_answers]
    return ([o for o in sorted(out, key=lambda o: -o["accuracy"]) if o["accuracy"] >= 75][:5],
            [o for o in sorted(out, key=lambda o: o["accuracy"]) if o["accuracy"] < 50][:5])


def visible_announcements(course_ids, include_platform=True):
    now = timezone.now()
    scope = Q(course_id__in=course_ids) | (Q(course__isnull=True) if include_platform else Q(pk__in=[]))
    return (Announcement.objects.filter(scope, audience__in=("all", "students")).filter(Q(publish_at__isnull=True) | Q(publish_at__lte=now))
            .order_by("-is_pinned", "-created_at"))


def build_dashboard(user) -> dict:
    now, today = timezone.now(), timezone.localdate()
    enrollments = list(Enrollment.objects.filter(user=user, status__in=LIVE).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
                       .select_related("course", "last_lesson").order_by("-created_at"))
    course_ids = [e.course_id for e in enrollments]
    streak = getattr(user, "streak", None)
    streak_current = streak.current if streak and streak.last_active_date and streak.last_active_date >= today - timedelta(days=1) else 0

    secs = {a["day"]: a["s"] for a in LearningActivity.objects.filter(user=user, day__gte=today - timedelta(days=6)).values("day").annotate(s=Sum("seconds"))}
    days = [{"date": (today - timedelta(days=i)).isoformat(), "minutes": secs.get(today - timedelta(days=i), 0) // 60} for i in range(6, -1, -1)]
    total_secs = LearningActivity.objects.filter(user=user).aggregate(s=Sum("seconds"))["s"] or 0
    goal = goal_minutes(user)
    today_min = secs.get(today, 0) // 60

    submitted = Submission.objects.filter(user=user, assignment__course_id__in=course_ids).values("assignment_id")
    deadlines = Assignment.objects.filter(course_id__in=course_ids, is_published=True, due_at__gte=now).exclude(pk__in=submitted).order_by("due_at")[:5]
    quizzes = (Quiz.objects.filter(course_id__in=course_ids, is_published=True).filter(Q(starts_at__gt=now) | Q(starts_at__lte=now, ends_at__gt=now))
               .order_by("starts_at", "ends_at")[:5])
    classes = LiveClass.objects.filter(course_id__in=course_ids, is_cancelled=False, start_at__gte=now - timedelta(minutes=30)).order_by("start_at")[:5]

    resume_progress = {}
    last_ids = [e.last_lesson_id for e in enrollments if e.last_lesson_id]
    if last_ids:
        from .models import LessonProgress

        resume_progress = {(p.enrollment_id, p.lesson_id): p.position_seconds for p in LessonProgress.objects.filter(
            enrollment__in=[e.pk for e in enrollments], lesson_id__in=last_ids)}
    continuing = sorted([e for e in enrollments if e.status == "active" and e.last_accessed_at], key=lambda e: e.last_accessed_at, reverse=True)[:3]

    cats = {e.course.category_id for e in enrollments if e.course.category_id}
    recommended = (Course.objects.filter(status="published", deleted_at__isnull=True).exclude(pk__in=course_ids)
                   .annotate(same=Case(When(category_id__in=cats, then=Value(1)), default=Value(0), output_field=IntegerField()))
                   .order_by("-same", "-rating_avg", "-enrolled_count", "-id")[:6])
    strengths, weak = topic_strengths(user)
    points = PointsLedger.objects.filter(user=user).aggregate(s=Sum("points"))["s"] or 0
    return {
        "welcome": {"name": user.name, "has_courses": bool(enrollments)},
        "stats": {"enrolled": len(enrollments), "in_progress": sum(1 for e in enrollments if e.status == "active"),
                  "completed_courses": Enrollment.objects.filter(user=user, status="completed").count(),
                  "certificates": Certificate.objects.filter(user=user, status="active").count(),
                  "learning_hours": round(total_secs / 3600, 2), "points": points, "badges": UserBadge.objects.filter(user=user).count()},
        "streak": {"current": streak_current, "longest": streak.longest if streak else 0, "last_active_date": streak.last_active_date if streak else None},
        "daily_goal": {"minutes": goal, "today_minutes": today_min, "met": today_min >= goal},
        "weekly_learning": {"days": days, "total_hours": round(sum(secs.values()) / 3600, 2)},
        "continue_learning": [{
            "enrollment_id": e.pk, "course": {"id": e.course_id, "slug": e.course.slug, "title": e.course.title}, "progress_percent": str(e.progress_percent),
            "last_accessed_at": e.last_accessed_at,
            "resume": ({"lesson_id": e.last_lesson_id, "lesson_title": e.last_lesson.title, "position_seconds": resume_progress.get((e.pk, e.last_lesson_id), 0)}
                       if e.last_lesson_id else None)} for e in continuing],
        "enrolled_courses": [{"enrollment_id": e.pk, "course_id": e.course_id, "slug": e.course.slug, "title": e.course.title, "status": e.status,
                              "progress_percent": str(e.progress_percent), "expires_at": e.expires_at} for e in enrollments[:12]],
        "upcoming_live_classes": [{"id": c.pk, "title": c.title, "course_id": c.course_id, "start_at": c.start_at, "duration_minutes": c.duration_minutes} for c in classes],
        "assignment_deadlines": [{"id": a.pk, "title": a.title, "course_id": a.course_id, "due_at": a.due_at} for a in deadlines],
        "quiz_schedule": [{"id": q.pk, "title": q.title, "course_id": q.course_id, "starts_at": q.starts_at, "ends_at": q.ends_at} for q in quizzes],
        "announcements": [{"id": a.pk, "title": a.title, "course_id": a.course_id, "is_pinned": a.is_pinned, "created_at": a.created_at} for a in visible_announcements(course_ids)[:5]],
        "notifications": {"unread": Notification.objects.filter(user=user, read_at__isnull=True).count(),
                          "latest": list(Notification.objects.filter(user=user).values("id", "title", "category", "read_at", "created_at")[:5])},
        "badges": list(UserBadge.objects.filter(user=user).order_by("-awarded_at").values("awarded_at", code=F("badge__code"), name=F("badge__name"))[:8]),
        "strengths": strengths, "weak_topics": weak,
        "recommended_courses": [{"id": c.pk, "slug": c.slug, "title": c.title, "rating_avg": str(c.rating_avg), "price": str(c.current_price)} for c in recommended],
    }
