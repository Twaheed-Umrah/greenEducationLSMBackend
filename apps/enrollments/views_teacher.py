"""Teacher view of a course's learners. Owner or delegated staff only; other teachers get 404 (no existence leak).
Assistants may view and remind; enrolling/removing needs content-editing rights (owner or co-instructor)."""
import hashlib
from decimal import Decimal

from django.db.models import Avg, Count, DecimalField, Exists, F, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.assessments.models import Assignment, Attempt, Quiz, Submission
from apps.catalog import services as catalog_services
from apps.catalog.models import Lesson
from apps.catalog.views_teacher import own_course_or_404
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.common.exports import export_response
from apps.common.permissions import IsApprovedTeacher
from apps.common.sanitize import clean_text
from apps.common.throttling import throttled
from apps.engagement.notifications import notify

from . import services
from .models import Enrollment, EnrollmentEvent, LessonProgress
from .serializers import passthrough

TAGS = ["Teacher: students"]
PERMS = [IsAuthenticated, IsApprovedTeacher]
VISIBLE = ("active", "completed", "expired")
ATTEMPT_DONE = ("graded", "submitted", "auto_submitted")
Obj = passthrough


def _q2(v):
    return None if v is None else str(Decimal(v).quantize(Decimal("0.01")))


def _best_attempts(user_ref, course_ref):
    """The learner's best finished attempt per quiz (ties -> earliest), as a queryset."""
    base = Attempt.objects.filter(status__in=ATTEMPT_DONE, percent__isnull=False)
    better = base.filter(user=OuterRef("user"), quiz=OuterRef("quiz")).filter(Q(percent__gt=OuterRef("percent")) | Q(percent=OuterRef("percent"), pk__lt=OuterRef("pk")))
    return base.filter(user=user_ref, quiz__course=course_ref).exclude(Exists(better))


def students_queryset(course, params):
    """Learners of a course with progress/score annotations computed in SQL (constant query count, filterable and sortable)."""
    now = timezone.now()
    best = _best_attempts(OuterRef("user_id"), OuterRef("course_id"))
    scalar = lambda qs, grp, agg, out: Subquery(qs.order_by().values(grp).annotate(v=agg).values("v"), output_field=out)
    qs = (Enrollment.objects.filter(course=course, status__in=VISIBLE).select_related("user").annotate(
        quiz_score=scalar(best, "user", Avg("percent"), DecimalField(max_digits=6, decimal_places=2)),
        quizzes_attempted=Coalesce(scalar(best, "user", Count("quiz", distinct=True), IntegerField()), 0),
        quizzes_total=Coalesce(scalar(Quiz.objects.filter(course=OuterRef("course_id"), is_published=True), "course", Count("pk"), IntegerField()), 0),
        assignments_total=Coalesce(scalar(Assignment.objects.filter(course=OuterRef("course_id"), is_published=True), "course", Count("pk"), IntegerField()), 0),
        assignments_submitted=Coalesce(scalar(Submission.objects.filter(user=OuterRef("user_id"), assignment__course=OuterRef("course_id"), assignment__is_published=True),
                                              "user", Count("assignment", distinct=True), IntegerField()), 0),
        assignments_graded=Coalesce(scalar(Submission.objects.filter(user=OuterRef("user_id"), assignment__course=OuterRef("course_id"), assignment__is_published=True).filter(
            Q(status="graded") | Q(marks__isnull=False)), "user", Count("assignment", distinct=True), IntegerField()), 0)))
    p = params

    def number(key):
        try:
            return Decimal(p[key])
        except Exception:
            raise ServiceError(f"{key} must be a number.", "invalid_filter", 400)

    if p.get("status"):
        if p["status"] not in VISIBLE:
            raise ServiceError("Unknown status.", "invalid_filter", 400)
        qs = qs.filter(status=p["status"])
    if p.get("q"):
        qs = qs.filter(Q(user__name__icontains=p["q"][:100]) | Q(user__email__icontains=p["q"][:100]))
    for key, field, op in (("progress_min", "progress_percent", "gte"), ("progress_max", "progress_percent", "lte"), ("score_min", "quiz_score", "gte"), ("score_max", "quiz_score", "lte")):
        if p.get(key):
            qs = qs.filter(**{f"{field}__{op}": number(key)})
    if p.get("inactive_days"):
        if not p["inactive_days"].isdigit():
            raise ServiceError("inactive_days must be a whole number.", "invalid_filter", 400)
        cutoff = now - timezone.timedelta(days=int(p["inactive_days"]))
        qs = qs.filter(Q(last_accessed_at__lt=cutoff) | Q(last_accessed_at__isnull=True, created_at__lt=cutoff))
    order = {"progress": [F("progress_percent").asc()], "-progress": [F("progress_percent").desc()], "score": [F("quiz_score").asc(nulls_last=True)],
             "-score": [F("quiz_score").desc(nulls_last=True)], "name": [F("user__name").asc()], "-name": [F("user__name").desc()], "enrolled": [F("created_at").desc()]}.get(p.get("ordering"))
    return qs.order_by(*(order or [F("last_accessed_at").desc(nulls_last=True)]), "-id")


class StudentRowSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()
    quiz_score = serializers.SerializerMethodField()
    quizzes = serializers.SerializerMethodField()
    assignments = serializers.SerializerMethodField()
    last_active = serializers.DateTimeField(source="last_accessed_at", read_only=True)
    enrolled_at = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = Enrollment
        fields = ("id", "user", "status", "progress_percent", "quiz_score", "quizzes", "assignments", "last_active", "enrolled_at", "expires_at", "completed_at")

    def get_user(self, e):
        return {"id": e.user_id, "name": e.user.name, "email": e.user.email}

    def get_quiz_score(self, e):
        return _q2(e.quiz_score)

    def get_quizzes(self, e):
        return {"attempted": e.quizzes_attempted, "total": e.quizzes_total}

    def get_assignments(self, e):
        return {"submitted": e.assignments_submitted, "graded": e.assignments_graded, "total": e.assignments_total}


FILTER_PARAMS = [OpenApiParameter(n, str) for n in ("status", "q", "progress_min", "progress_max", "score_min", "score_max", "inactive_days", "ordering")]


class StudentsView(generics.ListAPIView):
    """GET: learners of one of my courses. POST: enroll a student for free (owner/co-instructor)."""

    permission_classes = PERMS
    serializer_class = StudentRowSerializer

    @extend_schema(tags=TAGS, summary="Learners of one of my courses", parameters=FILTER_PARAMS)
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        return students_queryset(own_course_or_404(self.request.user, self.kwargs["course_id"], content=False), self.request.query_params)

    @extend_schema(tags=TAGS, summary="Enroll a student (scholarship / invite). Needs content-editing rights.", request=Obj("TeacherEnrollRequest"), responses={201: Obj("Enrollment")})
    def post(self, request, course_id):
        course = own_course_or_404(request.user, course_id, content=False)
        if not catalog_services.can_manage_course(request.user, course, content=True):
            raise Forbidden("Your role on this course cannot enroll students.", "permission_denied")
        reason = clean_text(str(request.data.get("reason") or ""))[:300]
        if not reason:
            raise ServiceError("A reason is required.", "reason_required", 400)
        user = User.objects.filter(email__iexact=str(request.data.get("email") or "").strip(), role="student").first()
        if not user:
            raise NotFound("No student account with that email.")
        enr, created = services.enroll(user, course, "gift", actor=request.user, reason=reason)
        if not created:
            raise Conflict("This student is already enrolled.", "already_enrolled")
        log_action(request.user, "enrollment.teacher_enroll", enr, reason=reason)
        notify(user, "enrollment_confirmed", {"course": course.title}, dedupe_key=f"enrolled:{enr.pk}")
        return Response({"id": enr.pk, "status": enr.status, "user_id": user.pk}, status=201)


class StudentsExportView(APIView):
    permission_classes = PERMS

    @extend_schema(tags=TAGS, summary="Export the (filtered) learner list", parameters=FILTER_PARAMS + [OpenApiParameter("fmt", str, enum=["csv", "xlsx"])], responses=bytes)
    def get(self, request, course_id):
        course = own_course_or_404(request.user, course_id, content=False)
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "invalid_format", 400)
        date = lambda d: d.date().isoformat() if d else ""
        rows = [[e.user.name, e.user.email, e.status, str(e.progress_percent), _q2(e.quiz_score) or "", date(e.created_at), date(e.last_accessed_at), date(e.completed_at)]
                for e in students_queryset(course, request.query_params).iterator(chunk_size=500)]
        log_action(request.user, "students.export", course, rows=len(rows), fmt=fmt)
        return export_response(fmt, ["Name", "Email", "Status", "Progress %", "Quiz score %", "Enrolled", "Last active", "Completed"], rows,
                               filename=f"students-{course.slug}", title=f"Students: {course.title}")


def _enrollment(course, pk) -> Enrollment:
    e = Enrollment.objects.filter(pk=pk, course=course, status__in=VISIBLE).select_related("user").first()
    if not e:
        raise NotFound("Student not found.")
    return e


class StudentDetailView(APIView):
    permission_classes = PERMS

    @extend_schema(tags=TAGS, summary="One learner's progress, scores and activity timeline", responses=Obj("StudentDetail"))
    def get(self, request, course_id, enrollment_id):
        course = own_course_or_404(request.user, course_id, content=False)
        e = _enrollment(course, enrollment_id)
        progress = {p.lesson_id: p for p in LessonProgress.objects.filter(enrollment=e)}
        lessons = Lesson.objects.filter(section__course=course, section__is_active=True, is_active=True).order_by("section__position", "position", "id")
        attempts = list(Attempt.objects.filter(user=e.user, quiz__course=course, status__in=ATTEMPT_DONE).select_related("quiz").order_by("quiz_id", "number"))
        subs = list(Submission.objects.filter(user=e.user, assignment__course=course).select_related("assignment").order_by("assignment_id", "attempt_no"))
        events = list(EnrollmentEvent.objects.filter(enrollment=e).order_by("-created_at", "-id")[:100])
        tl = [{"type": f"enrollment.{ev.action}", "at": ev.created_at, "detail": ev.reason} for ev in events]
        tl += [{"type": "lesson.completed", "at": p.completed_at, "detail": p.lesson_id} for p in progress.values() if p.completed and p.completed_at]
        tl += [{"type": "quiz.attempt", "at": a.submitted_at or a.started_at, "detail": {"quiz": a.quiz.title, "percent": _q2(a.percent), "passed": a.passed}} for a in attempts]
        tl += [{"type": "assignment.submission", "at": s.submitted_at, "detail": {"assignment": s.assignment.title, "status": s.status, "late": s.is_late}} for s in subs]
        tl.sort(key=lambda t: t["at"], reverse=True)
        for t in tl:
            t["at"] = t["at"].isoformat()
        best = {}
        for a in attempts:
            if a.percent is not None and (a.quiz_id not in best or a.percent > best[a.quiz_id]):
                best[a.quiz_id] = a.percent
        return Response({
            "id": e.pk, "user": {"id": e.user_id, "name": e.user.name, "email": e.user.email}, "status": e.status, "progress_percent": str(e.progress_percent),
            "enrolled_at": e.created_at, "expires_at": e.expires_at, "completed_at": e.completed_at, "last_active": e.last_accessed_at,
            "quiz_score": _q2(sum(best.values()) / len(best)) if best else None,
            "lessons": [{"id": l.pk, "title": l.title, "type": l.type, "completed": bool(progress.get(l.pk) and progress[l.pk].completed),
                         "watched_seconds": progress[l.pk].watched_seconds if l.pk in progress else 0} for l in lessons],
            "quiz_attempts": [{"quiz_id": a.quiz_id, "quiz": a.quiz.title, "number": a.number, "percent": _q2(a.percent), "passed": a.passed, "submitted_at": a.submitted_at} for a in attempts],
            "submissions": [{"assignment_id": s.assignment_id, "assignment": s.assignment.title, "attempt_no": s.attempt_no, "status": s.status,
                             "marks": _q2(s.marks), "is_late": s.is_late} for s in subs],
            "timeline": tl, "history": [{"action": ev.action, "reason": ev.reason, "at": ev.created_at} for ev in events]})


def _send_reminder(user, enr, course, message, day):
    """Returns the Notification, or None when the same message was already sent to this learner today."""
    if message:
        digest = hashlib.sha1(message.encode()).hexdigest()[:10]
        return notify(user, "announcement", {"title": f"Message from your instructor: {course.title}", "body": message}, dedupe_key=f"remind:{enr.pk}:{day}:{digest}")
    return notify(user, "inactivity", {"course": course.title}, dedupe_key=f"nudge:{enr.pk}:{day}")


@throttled("messaging")
class NudgeView(APIView):
    permission_classes = PERMS

    @extend_schema(tags=TAGS, summary="Remind one learner (default study nudge or a custom plain-text message; once per day)", request=Obj("NudgeRequest"), responses=Obj("Sent"))
    def post(self, request, course_id, enrollment_id):
        course = own_course_or_404(request.user, course_id, content=False)
        e = _enrollment(course, enrollment_id)
        if e.status != "active" or not services.effective_access(e):
            raise Conflict("Only learners with active access can be reminded.", "enrollment_inactive")
        message = clean_text(str(request.data.get("message") or ""))[:1000]
        if _send_reminder(e.user, e, course, message, timezone.localdate().isoformat()) is None:
            raise Conflict("This learner was already reminded today.", "already_reminded")
        log_action(request.user, "enrollment.nudge", e)
        return Response({"sent": True})


@throttled("bulk_notify")
class RemindView(APIView):
    permission_classes = PERMS

    @extend_schema(tags=TAGS, summary="Message several learners: enrollment_ids, inactive_days, or all", request=Obj("RemindRequest"), responses=Obj("RemindResult"))
    def post(self, request, course_id):
        course = own_course_or_404(request.user, course_id, content=False)
        d = request.data
        message = clean_text(str(d.get("message") or ""))[:1000]
        if not message:
            raise ServiceError("A message is required.", "message_required", 400)
        qs = Enrollment.objects.filter(course=course, status="active").select_related("user")
        if d.get("all") is True:
            pass
        elif d.get("enrollment_ids"):
            ids = d["enrollment_ids"]
            if not isinstance(ids, list) or len(ids) > 1000 or not all(isinstance(i, int) for i in ids):
                raise ServiceError("enrollment_ids must be a list of up to 1000 ids.", "invalid_ids", 400)
            qs = qs.filter(pk__in=ids)
        elif d.get("inactive_days") is not None:
            if not isinstance(d["inactive_days"], int) or d["inactive_days"] < 1:
                raise ServiceError("inactive_days must be a positive whole number.", "invalid_filter", 400)
            cutoff = timezone.now() - timezone.timedelta(days=d["inactive_days"])
            qs = qs.filter(Q(last_accessed_at__lt=cutoff) | Q(last_accessed_at__isnull=True, created_at__lt=cutoff))
        else:
            raise ServiceError("Choose recipients: enrollment_ids, inactive_days or all.", "recipients_required", 400)
        day, sent, dup, total = timezone.localdate().isoformat(), 0, 0, 0
        for e in qs[:5000]:
            if not services.effective_access(e):
                continue
            total += 1
            if _send_reminder(e.user, e, course, message, day) is None:
                dup += 1
            else:
                sent += 1
        log_action(request.user, "enrollment.group_reminder", course, recipients=total, sent=sent)
        return Response({"recipients": total, "sent": sent, "skipped_duplicates": dup})


class RemoveStudentView(APIView):
    permission_classes = PERMS

    @extend_schema(tags=TAGS, summary="Remove a learner from my course (revokes the enrollment; reason required)", request=Obj("RemoveRequest"), responses=Obj("Enrollment"))
    def post(self, request, course_id, enrollment_id):
        course = own_course_or_404(request.user, course_id, content=False)
        if not catalog_services.can_manage_course(request.user, course, content=True):
            raise Forbidden("Your role on this course cannot remove students.", "permission_denied")
        e = _enrollment(course, enrollment_id)
        reason = clean_text(str(request.data.get("reason") or ""))[:300]
        if not reason:
            raise ServiceError("A reason is required.", "reason_required", 400)
        e = services.revoke(request.user, e, reason=reason)
        return Response({"id": e.pk, "status": e.status})
