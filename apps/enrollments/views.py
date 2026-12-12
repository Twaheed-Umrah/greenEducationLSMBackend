"""Student learning APIs: dashboard, my courses, course player (outline), lesson content, heartbeat/completion, course announcements."""
from django.db.models import Count, F, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.lesson_access import lesson_payload
from apps.catalog.models import Lesson
from apps.common.exceptions import NotFound, ServiceError
from apps.common.permissions import IsStudent
from apps.common.throttling import throttled

from . import progress
from .dashboard import build_dashboard, visible_announcements
from .models import Enrollment, LessonProgress
from .serializers import HeartbeatSerializer, MyCourseSerializer, access_info, display_status, passthrough
from .services import effective_access

TAGS = ["Learning"]
STATUSES = ("in-progress", "not-started", "completed", "expired", "archived")
STUDENT = [IsAuthenticated, IsStudent]
Obj = passthrough


def get_enrollment(user, course_id) -> Enrollment:
    """The caller's own enrollment (any non-revoked state, so expired learners get a precise error, not a 404). 404 never reveals other courses."""
    e = (Enrollment.objects.filter(user=user, course_id=course_id, course__deleted_at__isnull=True, status__in=("active", "completed", "expired"))
         .select_related("course__teacher").order_by("-created_at").first())
    if not e:
        raise NotFound("You are not enrolled in this course.")
    return e


def ordered_lessons(course):
    return list(Lesson.objects.filter(section__course=course, section__is_active=True, is_active=True)
                .select_related("section").order_by("section__position", "section_id", "position", "id"))


class DashboardView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Student dashboard (every figure computed from real data)", responses=Obj("StudentDashboard"))
    def get(self, request):
        return Response(build_dashboard(request.user))


class MyCoursesView(generics.ListAPIView):
    permission_classes = STUDENT
    serializer_class = MyCourseSerializer

    @extend_schema(tags=TAGS, summary="My courses", parameters=[OpenApiParameter("status", str, enum=list(STATUSES)), OpenApiParameter("q", str, description="Course title or instructor name"),
                                                               OpenApiParameter("ordering", str, enum=["recent", "progress", "-progress", "title", "enrolled"])])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        now, p = timezone.now(), self.request.query_params
        lessons = Lesson.objects.filter(section__course=OuterRef("course_id"), section__is_active=True, is_active=True)
        done = LessonProgress.objects.filter(enrollment=OuterRef("pk"), completed=True, lesson__is_active=True, lesson__section__is_active=True)
        count = lambda qs, grp: Coalesce(Subquery(qs.order_by().values(grp).annotate(c=Count("pk")).values("c"), output_field=IntegerField()), 0)
        qs = (Enrollment.objects.filter(user=self.request.user, status__in=("active", "completed", "expired"), course__deleted_at__isnull=True)
              .select_related("course__teacher").annotate(lessons_total=count(lessons, "section__course_id"), lessons_done=count(done, "enrollment_id")))
        live = Q(status__in=("active", "completed")) & (Q(expires_at__isnull=True) | Q(expires_at__gt=now)) & ~Q(course__status="archived")
        s = p.get("status")
        if s == "archived":
            qs = qs.filter(course__status="archived")
        elif s == "expired":
            qs = qs.filter(Q(status="expired") | (Q(status__in=("active", "completed")) & Q(expires_at__lte=now))).exclude(course__status="archived")
        elif s == "completed":
            qs = qs.filter(live, status="completed")
        elif s == "in-progress":
            qs = qs.filter(live, status="active").filter(Q(progress_percent__gt=0) | Q(last_accessed_at__isnull=False))
        elif s == "not-started":
            qs = qs.filter(live, status="active", progress_percent=0, last_accessed_at__isnull=True)
        elif s:
            raise ServiceError(f"status must be one of: {', '.join(STATUSES)}.", "invalid_filter", 400)
        if p.get("q"):
            q = p["q"][:100]
            qs = qs.filter(Q(course__title__icontains=q) | Q(course__teacher__name__icontains=q))
        order = {"progress": ("progress_percent", "id"), "-progress": ("-progress_percent", "id"), "title": ("course__title", "id"), "enrolled": ("-created_at", "-id")}.get(p.get("ordering"))
        return qs.order_by(*order) if order else qs.order_by(F("last_accessed_at").desc(nulls_last=True), "-created_at", "-id")


def _lock_dict(lock):
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in lock.items()} if lock else None


class OutlineView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Course player outline: sections, lessons, progress, locks, prev/next, resume point, access window", responses=Obj("CourseOutline"))
    def get(self, request, course_id):
        enr = get_enrollment(request.user, course_id)
        course, active = enr.course, effective_access(enr)
        done = set(LessonProgress.objects.filter(enrollment=enr, completed=True).values_list("lesson_id", flat=True))
        positions = dict(LessonProgress.objects.filter(enrollment=enr).values_list("lesson_id", "position_seconds"))
        lessons = ordered_lessons(course)
        ids = [l.pk for l in lessons]
        by_section, sections = {}, []
        for s in course.sections.filter(is_active=True).order_by("position", "id"):
            by_section[s.pk] = {"id": s.pk, "title": s.title, "description": s.description, "lessons": []}
            sections.append(by_section[s.pk])
        locks = {}
        for i, l in enumerate(lessons):
            locks[l.pk] = _lock_dict(progress.lesson_lock(enr, l, done)) if active else {"reason": "access_expired"}
            by_section[l.section_id]["lessons"].append({
                "id": l.pk, "title": l.title, "type": l.type, "duration_seconds": l.duration_seconds, "is_mandatory": l.is_mandatory, "is_preview": l.is_preview,
                "completed": l.pk in done, "position_seconds": positions.get(l.pk, 0), "locked": bool(locks[l.pk]), "lock": locks[l.pk],
                "previous_lesson_id": ids[i - 1] if i else None, "next_lesson_id": ids[i + 1] if i + 1 < len(ids) else None})
        for s in sections:
            n, c = len(s["lessons"]), sum(1 for l in s["lessons"] if l["completed"])
            s["progress"] = {"lessons": n, "completed": c, "percent": f"{(100 * c / n if n else 0):.2f}"}
        resume = None
        if active:
            pick = next((l for l in lessons if l.pk == enr.last_lesson_id and l.pk not in done and not locks[l.pk]), None) or \
                next((l for l in lessons if l.pk not in done and not locks[l.pk]), None)
            resume = {"lesson_id": pick.pk, "position_seconds": positions.get(pick.pk, 0)} if pick else None
        cert = enr.certificates.filter(status="active").values("id", "number").first()
        return Response({
            "course": {"id": course.pk, "slug": course.slug, "title": course.title, "thumbnail": course.thumbnail.url if course.thumbnail else None},
            "enrollment": {"id": enr.pk, "status": enr.status, "display_status": display_status(enr), "progress_percent": str(enr.progress_percent),
                           "completed_at": enr.completed_at, "rules": enr.rules_snapshot, "certificate": cert},
            "access": access_info(enr), "resume": resume, "sections": sections})


def _lesson_for(enr, lesson_id) -> Lesson:
    lesson = (Lesson.objects.filter(pk=lesson_id, section__course_id=enr.course_id, is_active=True, section__is_active=True)
              .select_related("section__course", "live_class").prefetch_related("resources", "subtitles").first())
    if not lesson:
        raise NotFound("Lesson not found.")
    return lesson


class LessonContentView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Lesson content (signed media URLs; entitlement + drip/prerequisite enforced)", responses=Obj("LessonContent"))
    def get(self, request, course_id, lesson_id):
        enr = get_enrollment(request.user, course_id)
        lesson = _lesson_for(enr, lesson_id)
        progress.check_access(enr, lesson)
        lp = LessonProgress.objects.filter(enrollment=enr, lesson=lesson).first()
        ids = [l.pk for l in ordered_lessons(enr.course)]
        i = ids.index(lesson.pk)
        Enrollment.objects.filter(pk=enr.pk).update(last_lesson=lesson, last_accessed_at=timezone.now())  # resume point
        data = lesson_payload(lesson, request.user, enrollment=enr)
        data["section"] = {"id": lesson.section_id, "title": lesson.section.title}
        data["progress"] = {"completed": bool(lp and lp.completed), "watched_seconds": lp.watched_seconds if lp else 0, "position_seconds": lp.position_seconds if lp else 0}
        data["previous_lesson_id"], data["next_lesson_id"] = (ids[i - 1] if i else None), (ids[i + 1] if i + 1 < len(ids) else None)
        return Response(data)


def _progress_payload(lp, enr):
    enr.refresh_from_db(fields=["progress_percent", "status", "completed_at"])
    return {"lesson_id": lp.lesson_id, "completed": lp.completed, "position_seconds": lp.position_seconds, "watched_seconds": lp.watched_seconds,
            "progress_percent": str(enr.progress_percent), "course_completed": bool(enr.completed_at)}


@throttled("heartbeat")
class HeartbeatView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Player heartbeat. The server credits watch time from timing; the client cannot assert completion.",
                   request=HeartbeatSerializer, responses=Obj("LessonProgressState"))
    def post(self, request, course_id, lesson_id):
        enr = get_enrollment(request.user, course_id)
        ser = HeartbeatSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        lesson = _lesson_for(enr, lesson_id)
        lp = progress.heartbeat(enr, lesson, ser.validated_data["position_seconds"], speed=ser.validated_data["speed"])
        return Response(_progress_payload(lp, enr))


class LessonCompleteView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Mark a manual-completion lesson complete (idempotent)", request=None, responses=Obj("LessonProgressState"))
    def post(self, request, course_id, lesson_id):
        enr = get_enrollment(request.user, course_id)
        lp = progress.mark_complete(enr, _lesson_for(enr, lesson_id))
        return Response(_progress_payload(lp, enr))


class CourseAnnouncementsView(APIView):
    permission_classes = STUDENT

    @extend_schema(tags=TAGS, summary="Announcements of a course I am enrolled in", responses=Obj("Announcement")(many=True))
    def get(self, request, course_id):
        enr = get_enrollment(request.user, course_id)
        return Response([{"id": a.pk, "title": a.title, "body": a.body, "is_pinned": a.is_pinned, "created_at": a.created_at}
                         for a in visible_announcements([enr.course_id], include_platform=False)[:100]])
