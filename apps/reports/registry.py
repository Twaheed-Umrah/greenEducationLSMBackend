"""Report catalogue. Every report is one SQL-aggregated query set (no Python loops over large tables) returning (columns, rows).
`scope` is None for the whole platform or a teacher User (then only that teacher's courses / sales are included)."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Callable

from django.db.models import Avg, Case, Count, DecimalField, F, IntegerField, Q, Sum, Value, When
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.common.exceptions import ServiceError

MAX_DAYS = 366


@dataclass
class Params:
    start: datetime
    end: datetime               # exclusive
    course: int | None = None
    limit: int = 1000


def parse_params(raw) -> Params:
    """from/to are inclusive YYYY-MM-DD dates (default: the last 30 days), at most 366 days apart."""
    def d(key, default):
        v = raw.get(key)
        if not v:
            return default
        try:
            return date.fromisoformat(str(v))
        except ValueError:
            raise ServiceError(f"'{key}' must be YYYY-MM-DD.", "validation_error", 400, {key: ["Invalid date."]})

    today = timezone.localdate()
    to_d = d("to", today)
    days = raw.get("days")
    if days not in (None, ""):          # relative window (used by scheduled reports): the last N days ending at `to`
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise ServiceError("'days' must be a number.", "validation_error", 400)
        if not 1 <= days <= MAX_DAYS:
            raise ServiceError(f"'days' must be between 1 and {MAX_DAYS}.", "validation_error", 400)
        from_d = to_d - timedelta(days=days - 1)
    else:
        from_d = d("from", to_d - timedelta(days=29))
    if from_d > to_d:
        raise ServiceError("'from' must not be after 'to'.", "validation_error", 400)
    if (to_d - from_d).days >= MAX_DAYS:
        raise ServiceError(f"The date range may not exceed {MAX_DAYS} days.", "validation_error", 400)
    tz = timezone.get_current_timezone()
    course = raw.get("course")
    if course not in (None, ""):
        if not str(course).isdigit():
            raise ServiceError("'course' must be a course id.", "validation_error", 400)
        course = int(course)
    try:
        limit = min(max(int(raw.get("limit", 1000)), 1), 5000)
    except (TypeError, ValueError):
        raise ServiceError("'limit' must be a number.", "validation_error", 400)
    return Params(timezone.make_aware(datetime.combine(from_d, time.min), tz), timezone.make_aware(datetime.combine(to_d + timedelta(days=1), time.min), tz), course or None, limit)


@dataclass
class Report:
    key: str
    title: str
    description: str
    run: Callable
    teacher: bool = True        # available to teachers (scoped to their courses)
    sensitive: bool = False     # needs finance.view for admins
    columns: tuple = ()


def _courses(scope, p, field="course"):
    """Filter dict restricting a query to the scope's courses (and the optional course param)."""
    f = {}
    if scope is not None:
        f[f"{field}__teacher"] = scope
    if p.course:
        f[f"{field}_id"] = p.course
    return f


def _day(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _money(v):
    return Decimal(v or 0).quantize(Decimal("0.01"))


# ------------------------------------------------------------------ users
def registrations(scope, p):
    from apps.accounts.models import User

    rows = User.objects.filter(date_joined__gte=p.start, date_joined__lt=p.end).annotate(d=TruncDate("date_joined")).values("d").annotate(
        students=Count("id", filter=Q(role="student")), teachers=Count("id", filter=Q(role="teacher")), staff=Count("id", filter=~Q(role__in=("student", "teacher")))).order_by("d")
    return ["Date", "Students", "Teachers", "Staff"], [[_day(r["d"]), r["students"], r["teachers"], r["staff"]] for r in rows[: p.limit]]


def active_users(scope, p):
    from apps.accounts.models import UserSession

    rows = UserSession.objects.filter(last_seen_at__gte=p.start, last_seen_at__lt=p.end).annotate(d=TruncDate("last_seen_at")).values("d").annotate(users=Count("user", distinct=True)).order_by("d")
    return ["Date", "Active users"], [[_day(r["d"]), r["users"]] for r in rows[: p.limit]]


def geography(scope, p):
    from apps.enrollments.models import Enrollment

    qs = Enrollment.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p))
    rows = qs.values(country=F("user__profile__country")).annotate(learners=Count("user", distinct=True), enrollments=Count("id")).order_by("-learners")
    return ["Country", "Learners", "Enrollments"], [[r["country"] or "Unknown", r["learners"], r["enrollments"]] for r in rows[: p.limit]]


def devices(scope, p):
    from apps.accounts.models import UserSession

    def kind(device):
        return Case(When(device__icontains="mobile", then=Value("Mobile")), When(device__icontains="android", then=Value("Mobile")), When(device__icontains="iphone", then=Value("Mobile")),
                    When(device__icontains="tablet", then=Value("Tablet")), When(device__icontains="ipad", then=Value("Tablet")), When(device="", then=Value("Unknown")), default=Value("Desktop"))

    rows = UserSession.objects.filter(created_at__gte=p.start, created_at__lt=p.end).annotate(k=kind("device")).values("k").annotate(sessions=Count("id"), users=Count("user", distinct=True)).order_by("-sessions")
    return ["Device class", "Sessions", "Users"], [[r["k"], r["sessions"], r["users"]] for r in rows]


# ------------------------------------------------------------------ learning
def enrollments(scope, p):
    from apps.enrollments.models import Enrollment

    qs = Enrollment.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p))
    rows = qs.values("course_id", "course__title").annotate(total=Count("id"), paid=Count("id", filter=Q(source="purchase")), free=Count("id", filter=Q(source="free")),
                                                           gifted=Count("id", filter=Q(source__in=("gift", "admin")))).order_by("-total")
    return ["Course ID", "Course", "Enrollments", "Purchased", "Free", "Gift/Admin"], [[r["course_id"], r["course__title"], r["total"], r["paid"], r["free"], r["gifted"]] for r in rows[: p.limit]]


def enrollment_trend(scope, p):
    from apps.enrollments.models import Enrollment

    rows = Enrollment.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).annotate(d=TruncDate("created_at")).values("d").annotate(n=Count("id")).order_by("d")
    return ["Date", "Enrollments"], [[_day(r["d"]), r["n"]] for r in rows]


def completions(scope, p):
    from apps.enrollments.models import Enrollment

    qs = Enrollment.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).exclude(status="revoked")
    rows = qs.values("course_id", "course__title").annotate(enrolled=Count("id"), completed=Count("id", filter=Q(completed_at__isnull=False)), avg_progress=Avg("progress_percent")).order_by("-enrolled")
    return ["Course ID", "Course", "Enrolled", "Completed", "Completion %", "Avg progress %"], [
        [r["course_id"], r["course__title"], r["enrolled"], r["completed"], round(r["completed"] * 100 / r["enrolled"], 1) if r["enrolled"] else 0, round(float(r["avg_progress"] or 0), 1)] for r in rows[: p.limit]]


def dropoff(scope, p):
    """Lesson-level funnel for one course: how many learners reached / completed each lesson."""
    from apps.catalog.models import Lesson
    from apps.enrollments.models import LessonProgress

    if not p.course:
        raise ServiceError("Choose a course (?course=<id>) for the drop-off report.", "validation_error", 400)
    from apps.catalog.models import Course

    if not Course.objects.filter(pk=p.course, **({"teacher": scope} if scope else {})).exists():
        raise ServiceError("Course not found.", "not_found", 404)
    lessons = Lesson.objects.filter(section__course_id=p.course, is_active=True).annotate(
        reached=Count("progress", filter=Q(progress__watched_seconds__gt=0) | Q(progress__completed=True), distinct=True),
        done=Count("progress", filter=Q(progress__completed=True), distinct=True), watch=Sum("progress__watched_seconds")).order_by("section__position", "position")
    return ["Section", "Lesson", "Reached", "Completed", "Completion %", "Watch hours"], [
        [l.section.title, l.title, l.reached, l.done, round(l.done * 100 / l.reached, 1) if l.reached else 0, round((l.watch or 0) / 3600, 2)] for l in lessons.select_related("section")[: p.limit]]


def ratings(scope, p):
    from apps.catalog.models import Review

    rows = Review.objects.filter(status="published", created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).values("course_id", "course__title").annotate(
        n=Count("id"), avg=Avg("rating"), five=Count("id", filter=Q(rating=5)), one=Count("id", filter=Q(rating__lte=2))).order_by("-n")
    return ["Course ID", "Course", "Reviews", "Average", "5-star", "1-2 star"], [[r["course_id"], r["course__title"], r["n"], round(float(r["avg"]), 2), r["five"], r["one"]] for r in rows[: p.limit]]


def watch_time(scope, p):
    from apps.enrollments.models import LessonProgress

    f = {"enrollment__course__teacher": scope} if scope else {}
    if p.course:
        f["enrollment__course_id"] = p.course
    rows = LessonProgress.objects.filter(updated_at__gte=p.start, updated_at__lt=p.end, **f).values("enrollment__course_id", "enrollment__course__title").annotate(
        secs=Sum("watched_seconds"), learners=Count("enrollment__user", distinct=True)).order_by("-secs")
    return ["Course ID", "Course", "Learners", "Watch hours"], [[r["enrollment__course_id"], r["enrollment__course__title"], r["learners"], round((r["secs"] or 0) / 3600, 2)] for r in rows[: p.limit]]


def assessments(scope, p):
    from apps.assessments.models import Attempt

    f = {"quiz__course__teacher": scope} if scope else {}
    if p.course:
        f["quiz__course_id"] = p.course
    rows = Attempt.objects.filter(submitted_at__gte=p.start, submitted_at__lt=p.end, status__in=("submitted", "graded", "auto_submitted"), **f).values("quiz_id", "quiz__title", "quiz__course__title").annotate(
        attempts=Count("id"), learners=Count("user", distinct=True), avg=Avg("percent"), passed=Count("id", filter=Q(passed=True))).order_by("-attempts")
    return ["Quiz ID", "Quiz", "Course", "Attempts", "Learners", "Avg score %", "Pass rate %"], [
        [r["quiz_id"], r["quiz__title"], r["quiz__course__title"], r["attempts"], r["learners"], round(float(r["avg"] or 0), 1), round(r["passed"] * 100 / r["attempts"], 1)] for r in rows[: p.limit]]


def certificates(scope, p):
    from apps.certificates.models import Certificate

    rows = Certificate.objects.filter(issued_at__gte=p.start, issued_at__lt=p.end, **_courses(scope, p)).values("course_id", "course__title").annotate(
        issued=Count("id"), active=Count("id", filter=Q(status="active")), revoked=Count("id", filter=Q(status="revoked"))).order_by("-issued")
    return ["Course ID", "Course", "Issued", "Active", "Revoked"], [[r["course_id"], r["course__title"], r["issued"], r["active"], r["revoked"]] for r in rows[: p.limit]]


# ------------------------------------------------------------------ money
def revenue(scope, p):
    """Platform: paid orders per day. Teacher: their earnings per day (sale, platform fee, own share)."""
    from apps.commerce.models import Order
    from apps.payouts.models import TeacherEarning

    if scope is not None:
        f = {"course_id": p.course} if p.course else {}
        rows = TeacherEarning.objects.filter(created_at__gte=p.start, created_at__lt=p.end, teacher=scope, **f).annotate(d=TruncDate("created_at")).values("d").annotate(
            sales=Count("id"), sale=Sum("sale_amount"), fee=Sum("platform_fee"), share=Sum("teacher_amount"), reversed_=Sum("reversed_amount")).order_by("d")
        return ["Date", "Sales", "Sale amount", "Platform fee", "Your share", "Refunded share"], [[_day(r["d"]), r["sales"], _money(r["sale"]), _money(r["fee"]), _money(r["share"]), _money(r["reversed_"])] for r in rows]
    rows = Order.objects.filter(paid_at__gte=p.start, paid_at__lt=p.end, status__in=("paid", "partially_refunded", "refunded")).annotate(d=TruncDate("paid_at")).values("d").annotate(
        orders=Count("id"), gross=Sum("total"), tax=Sum("tax_total"), discount=Sum("discount_total"), refunded=Sum("refunded_total")).order_by("d")
    return ["Date", "Orders", "Gross (incl. tax)", "Tax", "Discounts", "Refunded", "Net"], [
        [_day(r["d"]), r["orders"], _money(r["gross"]), _money(r["tax"]), _money(r["discount"]), _money(r["refunded"]), _money(r["gross"]) - _money(r["refunded"])] for r in rows]


def teacher_revenue(scope, p):
    from apps.payouts.models import TeacherEarning

    rows = TeacherEarning.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).values("teacher_id", "teacher__name").annotate(
        sales=Count("id"), sale=Sum("sale_amount"), fee=Sum("platform_fee"), share=Sum("teacher_amount"), reversed_=Sum("reversed_amount")).order_by("-sale")
    return ["Teacher ID", "Teacher", "Sales", "Sale amount", "Platform fee", "Teacher share", "Refunded share"], [
        [r["teacher_id"], r["teacher__name"], r["sales"], _money(r["sale"]), _money(r["fee"]), _money(r["share"]), _money(r["reversed_"])] for r in rows[: p.limit]]


def course_revenue(scope, p):
    from apps.payouts.models import TeacherEarning

    rows = TeacherEarning.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).values("course_id", "course__title").annotate(
        sales=Count("id"), sale=Sum("sale_amount"), fee=Sum("platform_fee"), share=Sum("teacher_amount")).order_by("-sale")
    return ["Course ID", "Course", "Sales", "Sale amount", "Platform fee", "Teacher share"], [[r["course_id"], r["course__title"], r["sales"], _money(r["sale"]), _money(r["fee"]), _money(r["share"])] for r in rows[: p.limit]]


def category_revenue(scope, p):
    from apps.payouts.models import TeacherEarning

    rows = TeacherEarning.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).values(cat=F("course__category__name")).annotate(
        sales=Count("id"), sale=Sum("sale_amount"), fee=Sum("platform_fee")).order_by("-sale")
    return ["Category", "Sales", "Sale amount", "Platform fee"], [[r["cat"] or "Uncategorised", r["sales"], _money(r["sale"]), _money(r["fee"])] for r in rows[: p.limit]]


def country_revenue(scope, p):
    from apps.payouts.models import TeacherEarning

    rows = TeacherEarning.objects.filter(created_at__gte=p.start, created_at__lt=p.end, **_courses(scope, p)).values("buyer_country").annotate(sales=Count("id"), sale=Sum("sale_amount")).order_by("-sale")
    return ["Country", "Sales", "Sale amount"], [[r["buyer_country"] or "Unknown", r["sales"], _money(r["sale"])] for r in rows[: p.limit]]


def transactions(scope, p):
    from apps.commerce.models import Payment

    rows = Payment.objects.filter(created_at__gte=p.start, created_at__lt=p.end).select_related("order__user").order_by("-created_at")[: p.limit]
    return ["Date", "Order", "Razorpay order", "Razorpay payment", "Status", "Method", "Amount", "Refunded", "Currency"], [
        [r.created_at.isoformat(timespec="seconds"), r.order.number, r.razorpay_order_id, r.razorpay_payment_id or "", r.status, r.method, _money(Decimal(r.amount_paise) / 100), _money(Decimal(r.refunded_paise) / 100), r.currency] for r in rows]


def refunds(scope, p):
    from apps.commerce.models import Refund

    rows = Refund.objects.filter(created_at__gte=p.start, created_at__lt=p.end).select_related("order").order_by("-created_at")[: p.limit]
    return ["Date", "Order", "Amount", "Status", "Reason"], [[r.created_at.isoformat(timespec="seconds"), r.order.number, _money(r.amount), r.status, r.reason] for r in rows]


def tax(scope, p):
    from apps.commerce.models import LedgerEntry

    rows = LedgerEntry.objects.filter(created_at__gte=p.start, created_at__lt=p.end, entry_type__in=("tax_collected", "tax_reversed")).annotate(d=TruncDate("created_at")).values("d").annotate(
        collected=Sum("amount", filter=Q(entry_type="tax_collected")), reversed_=Sum("amount", filter=Q(entry_type="tax_reversed"))).order_by("d")
    return ["Date", "GST collected", "GST reversed", "Net GST"], [[_day(r["d"]), _money(r["collected"]), _money(r["reversed_"]), _money(r["collected"]) + _money(r["reversed_"])] for r in rows]


def coupons(scope, p):
    from apps.commerce.models import CouponUsage

    rows = CouponUsage.objects.filter(created_at__gte=p.start, created_at__lt=p.end).values("coupon__code").annotate(uses=Count("id"), users=Count("user", distinct=True), discount=Sum("amount")).order_by("-uses")
    return ["Coupon", "Uses", "Users", "Discount given"], [[r["coupon__code"], r["uses"], r["users"], _money(r["discount"])] for r in rows[: p.limit]]


def referrals(scope, p):
    from apps.commerce.models import Referral

    rows = Referral.objects.filter(created_at__gte=p.start, created_at__lt=p.end).values("referrer_id", "referrer__name").annotate(
        signups=Count("id"), rewarded=Count("id", filter=Q(status="rewarded"))).order_by("-signups")
    return ["Referrer ID", "Referrer", "Signups", "Rewarded"], [[r["referrer_id"], r["referrer__name"], r["signups"], r["rewarded"]] for r in rows[: p.limit]]


def teacher_performance(scope, p):
    from apps.accounts.models import User

    rows = User.objects.filter(role="teacher").annotate(
        n_courses=Count("courses", filter=Q(courses__status="published", courses__deleted_at__isnull=True), distinct=True),
        students=Count("courses__enrollments", filter=Q(courses__enrollments__created_at__gte=p.start, courses__enrollments__created_at__lt=p.end), distinct=True),
        rating=Avg("courses__rating_avg", filter=Q(courses__rating_count__gt=0))).order_by("-students")
    return ["Teacher ID", "Teacher", "Published courses", "New learners", "Avg rating"], [[u.pk, u.name, u.n_courses, u.students, round(float(u.rating or 0), 2)] for u in rows[: p.limit]]


REPORTS = {r.key: r for r in [
    Report("registrations", "User registrations", "New accounts per day by role", registrations, teacher=False),
    Report("active_users", "Active users", "Distinct users seen per day", active_users, teacher=False),
    Report("geography", "Geography", "Learners by country", geography),
    Report("devices", "Device analytics", "Sessions by device class", devices, teacher=False),
    Report("enrollments", "Course enrollments", "Enrollments per course and source", enrollments),
    Report("enrollment_trend", "Enrollment trend", "Enrollments per day", enrollment_trend),
    Report("completions", "Completion rates", "Enrolled vs completed per course", completions),
    Report("dropoff", "Lesson drop-off", "Learners reaching/completing each lesson (needs ?course=)", dropoff),
    Report("ratings", "Ratings", "Published review statistics per course", ratings),
    Report("watch_time", "Watch time", "Hours watched per course", watch_time),
    Report("assessments", "Quiz results", "Attempts, average score and pass rate per quiz", assessments),
    Report("certificates", "Certificates", "Certificates issued per course", certificates),
    Report("revenue", "Revenue", "Daily revenue (teachers: own earnings)", revenue, sensitive=True),
    Report("course_revenue", "Revenue by course", "Sales and fees per course", course_revenue, sensitive=True),
    Report("category_revenue", "Revenue by category", "Sales and fees per category", category_revenue, sensitive=True),
    Report("country_revenue", "Revenue by country", "Sales by buyer country", country_revenue, sensitive=True),
    Report("teacher_revenue", "Teacher revenue", "Sales, platform fee and teacher share per teacher", teacher_revenue, teacher=False, sensitive=True),
    Report("transactions", "Razorpay transactions", "Payments with gateway ids and status", transactions, teacher=False, sensitive=True),
    Report("refunds", "Refunds", "Refund requests and outcomes", refunds, teacher=False, sensitive=True),
    Report("tax", "GST report", "Tax collected and reversed per day", tax, teacher=False, sensitive=True),
    Report("coupons", "Coupon usage", "Redemptions and discount given", coupons, teacher=False, sensitive=True),
    Report("referrals", "Referral performance", "Signups and rewards per referrer", referrals, teacher=False),
    Report("teacher_performance", "Teacher performance", "Courses, new learners and rating per teacher", teacher_performance, teacher=False),
]}


def run(key, scope, p: Params):
    rep = REPORTS.get(key)
    if rep is None or (scope is not None and not rep.teacher):
        raise ServiceError("Unknown report.", "not_found", 404)
    cols, rows = rep.run(scope, p)
    return cols, rows


def jsonable(v):
    return str(v) if isinstance(v, Decimal) else v
