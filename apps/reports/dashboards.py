"""Dashboard KPIs: real database aggregates, cached briefly (the admin one is shared by all admins)."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

TTL = 60


def _m(v):
    return str(Decimal(v or 0).quantize(Decimal("0.01")))


def admin_dashboard(*, sensitive: bool) -> dict:
    key = f"dash:admin:{int(sensitive)}"
    data = cache.get(key)
    if data is not None:
        return data
    from apps.accounts.models import TeacherProfile, User
    from apps.catalog.models import Course
    from apps.commerce.models import Order, Refund
    from apps.engagement.models import SupportTicket
    from apps.enrollments.models import Enrollment
    from apps.payouts.models import Payout

    now = timezone.now()
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    month = today.replace(day=1)
    u = User.objects.aggregate(students=Count("id", filter=Q(role="student", status="active")), teachers=Count("id", filter=Q(role="teacher", status="active")),
                               new_today=Count("id", filter=Q(date_joined__gte=today)), new_month=Count("id", filter=Q(date_joined__gte=month)))
    c = Course.objects.filter(deleted_at__isnull=True).aggregate(total=Count("id"), published=Count("id", filter=Q(status="published")), pending=Count("id", filter=Q(status="pending_approval")))
    e = Enrollment.objects.aggregate(total=Count("id"), today=Count("id", filter=Q(created_at__gte=today)), completed=Count("id", filter=Q(completed_at__isnull=False)))
    since = today - timedelta(days=29)
    signups = {r["d"]: r["n"] for r in User.objects.filter(date_joined__gte=since).annotate(d=TruncDate("date_joined")).values("d").annotate(n=Count("id"))}
    enr = {r["d"]: r["n"] for r in Enrollment.objects.filter(created_at__gte=since).annotate(d=TruncDate("created_at")).values("d").annotate(n=Count("id"))}
    days = [(since + timedelta(days=i)).date() for i in range(30)]
    top = list(Enrollment.objects.filter(created_at__gte=since).values("course_id", "course__title").annotate(n=Count("id")).order_by("-n")[:5])
    data = {
        "users": u, "courses": c, "enrollments": e,
        "pending": {"courses": c["pending"], "teachers": TeacherProfile.objects.filter(approval_status="pending").count(),
                    "tickets": SupportTicket.objects.filter(status__in=("open", "pending")).count()},
        "trends": {"signups": [{"date": d.isoformat(), "count": signups.get(d, 0)} for d in days], "enrollments": [{"date": d.isoformat(), "count": enr.get(d, 0)} for d in days]},
        "top_courses": [{"id": r["course_id"], "title": r["course__title"], "enrollments": r["n"]} for r in top],
        "generated_at": now.isoformat(),
    }
    if sensitive:
        paid = Order.objects.filter(status__in=("paid", "partially_refunded", "refunded"))
        r = paid.aggregate(today=Sum("total", filter=Q(paid_at__gte=today)), month=Sum("total", filter=Q(paid_at__gte=month)), total=Sum("total"), refunded=Sum("refunded_total"),
                           orders=Count("id"), orders_today=Count("id", filter=Q(paid_at__gte=today)))
        data["revenue"] = {"today": _m(r["today"]), "month": _m(r["month"]), "total": _m(r["total"]), "refunded": _m(r["refunded"]), "orders": r["orders"], "orders_today": r["orders_today"]}
        data["pending"]["refunds"] = Refund.objects.filter(status="requested").count()
        data["pending"]["payouts"] = Payout.objects.filter(status__in=("requested", "approved")).count()
    cache.set(key, data, TTL)
    return data


def teacher_dashboard(teacher) -> dict:
    from apps.assessments.models import Attempt, Submission
    from apps.catalog.models import Course, Review
    from apps.enrollments.models import Enrollment
    from apps.payouts import services as payouts

    courses = Course.objects.filter(teacher=teacher, deleted_at__isnull=True)
    now = timezone.now()
    since = now - timedelta(days=29)
    e = Enrollment.objects.filter(course__teacher=teacher)
    stats = e.aggregate(students=Count("user", distinct=True), enrollments=Count("id"), new_30d=Count("id", filter=Q(created_at__gte=since)), completed=Count("id", filter=Q(completed_at__isnull=False)))
    trend = {r["d"]: r["n"] for r in e.filter(created_at__gte=since).annotate(d=TruncDate("created_at")).values("d").annotate(n=Count("id"))}
    start = timezone.localdate() - timedelta(days=29)
    rating = Review.objects.filter(course__teacher=teacher, status="published").aggregate(avg=Avg("rating"), n=Count("id"))
    bal = payouts.balance(teacher)
    return {
        "courses": courses.aggregate(total=Count("id"), published=Count("id", filter=Q(status="published")), draft=Count("id", filter=Q(status="draft")), pending=Count("id", filter=Q(status="pending_approval"))),
        "students": stats,
        "rating": {"average": round(float(rating["avg"] or 0), 2), "count": rating["n"]},
        "earnings": {k: str(v) for k, v in bal.items() if k in ("pending", "available", "locked", "paid", "clawback_pending")},
        "pending_grading": {"quiz_attempts": Attempt.objects.filter(quiz__course__teacher=teacher, needs_manual_grading=True, status="submitted").count(),
                            "assignments": Submission.objects.filter(assignment__course__teacher=teacher, status="submitted").count()},
        "enrollment_trend": [{"date": (start + timedelta(days=i)).isoformat(), "count": trend.get(start + timedelta(days=i), 0)} for i in range(30)],
        "recent_reviews_unanswered": Review.objects.filter(course__teacher=teacher, status="published", reply="").count(),
    }
