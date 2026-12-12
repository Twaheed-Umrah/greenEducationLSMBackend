"""Live classes: teacher scheduling/attendance, learner schedule + join, calendar feed."""
from django.conf import settings
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog import services as catalog_services
from apps.catalog.models import Course
from apps.catalog.views_teacher import own_course_or_404
from apps.common.audit import log_action
from apps.common.exceptions import NotFound, ServiceError
from apps.common.permissions import IsApprovedTeacher
from apps.common.throttling import throttled
from apps.enrollments.models import Enrollment

from . import services
from .models import Attendance, LiveClass
from .serializers import AttendanceSerializer, LiveClassSerializer, LiveClassStudentSerializer, LiveClassWriteSerializer, passthrough

Obj = passthrough
TEACHER = [IsAuthenticated, IsApprovedTeacher]


def _own_class(user, pk, content=True):
    lc = LiveClass.objects.filter(pk=pk, course__deleted_at__isnull=True).select_related("course__teacher").first()
    if not lc:
        raise NotFound("Live class not found.")
    own_course_or_404(user, lc.course_id, content=content)
    return lc


def _entitled_course_ids(user):
    from apps.enrollments.services import effective_access

    rows = Enrollment.objects.filter(user=user, status__in=("active", "completed")).select_related("course")
    return [e.course_id for e in rows if effective_access(e)]


class TeacherLiveClassesView(generics.ListCreateAPIView):
    permission_classes = TEACHER
    serializer_class = LiveClassSerializer

    @extend_schema(tags=["Teacher: live classes"], summary="Live classes of my course", parameters=[OpenApiParameter("upcoming", bool)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        course = own_course_or_404(self.request.user, self.kwargs["course_id"], content=False)
        qs = LiveClass.objects.filter(course=course).select_related("course")
        if self.request.query_params.get("upcoming", "").lower() in ("1", "true"):
            qs = qs.filter(start_at__gte=timezone.now(), is_cancelled=False)
        return qs

    @extend_schema(tags=["Teacher: live classes"], summary="Schedule a live class (optional repeat {frequency: daily|weekly, count: 2..52}); enrolled learners are notified",
                   request=LiveClassWriteSerializer, responses=LiveClassSerializer(many=True))
    def post(self, request, course_id):
        course = own_course_or_404(request.user, course_id, content=True)
        ser = LiveClassWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = dict(ser.validated_data)
        repeat = data.pop("repeat", None)
        classes = services.create_live_classes(request.user, course, data, repeat)
        from .notifications import notify

        for lc in classes[:1]:
            for u in services.live_students(course).iterator(chunk_size=500):
                notify(u, "announcement", {"title": f"New live class: {lc.title}", "body": f"Starts {lc.start_at:%d %b %Y %H:%M} UTC."}, dedupe_key=f"live-new:{lc.pk}")
        return Response(LiveClassSerializer(classes, many=True).data, status=status.HTTP_201_CREATED)


class TeacherLiveClassDetailView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: live classes"], summary="Live class detail (includes the meeting link for staff)", responses=Obj("LiveClassStaff"))
    def get(self, request, pk):
        lc = _own_class(request.user, pk, content=False)
        return Response({**LiveClassSerializer(lc).data, "join_url": lc.join_url})

    @extend_schema(tags=["Teacher: live classes"], summary="Edit a live class (not after it ended or was cancelled)", request=LiveClassWriteSerializer, responses=LiveClassSerializer)
    def patch(self, request, pk):
        lc = _own_class(request.user, pk)
        if lc.is_cancelled:
            raise ServiceError("A cancelled class cannot be edited.", "class_cancelled", 409)
        ser = LiveClassWriteSerializer(lc, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.validated_data.pop("repeat", None)
        ser.save()
        log_action(request.user, "live_class.update", lc, fields=sorted(ser.validated_data))
        return Response(LiveClassSerializer(lc).data)

    @extend_schema(tags=["Teacher: live classes"], summary="Cancel a live class (idempotent; learners notified)", request=None, responses=LiveClassSerializer)
    def delete(self, request, pk):
        lc = _own_class(request.user, pk)
        services.cancel_live_class(request.user, lc, request.query_params.get("reason", ""))
        lc.refresh_from_db()
        return Response(LiveClassSerializer(lc).data)


class TeacherAttendanceView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: live classes"], summary="Attendance report", responses=Obj("AttendanceReport"))
    def get(self, request, pk):
        lc = _own_class(request.user, pk, content=False)
        rows = Attendance.objects.filter(live_class=lc).select_related("user")
        enrolled = services.live_students(lc.course).count()
        present = sum(1 for a in rows if a.status in ("present", "late"))
        return Response({"enrolled": enrolled, "present": present, "attendance_rate": round(present * 100 / enrolled, 1) if enrolled else 0.0,
                         "results": AttendanceSerializer(rows, many=True).data})

    @extend_schema(tags=["Teacher: live classes"], summary="Mark/override a learner's attendance", request=Obj("MarkAttendance"), responses=AttendanceSerializer)
    def post(self, request, pk):
        lc = _own_class(request.user, pk)
        try:
            uid = int(request.data.get("user"))
        except (TypeError, ValueError):
            raise ServiceError("user is required.", "invalid_user", 400)
        att = services.mark_attendance(request.user, lc, uid, request.data.get("status", ""))
        return Response(AttendanceSerializer(att).data)


class TeacherRecordingView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: live classes"], summary="Attach a recording link (https) after the class", request=Obj("Recording"), responses=LiveClassSerializer)
    def put(self, request, pk):
        lc = _own_class(request.user, pk)
        url = (request.data.get("recording_url") or "").strip()
        if url and not url.lower().startswith("https://"):
            raise ServiceError("Recording links must use https.", "invalid_url", 400)
        if len(url) > 500:
            raise ServiceError("Link too long.", "invalid_url", 400)
        lc.recording_url = url
        lc.save(update_fields=["recording_url", "updated_at"])
        log_action(request.user, "live_class.recording", lc)
        return Response(LiveClassSerializer(lc).data)


# ------------------------------------------------------------------ learner
class StudentLiveClassesView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = LiveClassStudentSerializer

    @extend_schema(tags=["Live classes"], summary="My live-class schedule (upcoming by default; ?past=true for history)", parameters=[OpenApiParameter("past", bool), OpenApiParameter("course", int)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        ids = _entitled_course_ids(self.request.user)
        p = self.request.query_params
        qs = LiveClass.objects.filter(course_id__in=ids, course__deleted_at__isnull=True).select_related("course")
        if p.get("course", "").isdigit():
            qs = qs.filter(course_id=int(p["course"]))
        if p.get("past", "").lower() in ("1", "true"):
            return qs.filter(start_at__lt=timezone.now()).order_by("-start_at")
        return qs.filter(start_at__gte=timezone.now() - timezone.timedelta(hours=12)).order_by("start_at")


@throttled("heartbeat")
class JoinLiveClassView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Live classes"], summary="Get the meeting link (entitled learners, inside the join window; records attendance)", request=None, responses=Obj("JoinInfo"))
    def post(self, request, pk):
        lc = LiveClass.objects.filter(pk=pk, course__deleted_at__isnull=True).select_related("course__teacher").first()
        if not lc:
            raise NotFound("Live class not found.")
        return Response(services.join_live_class(request.user, lc))


class LiveClassRecordingView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Live classes"], summary="Recording link for an ended class (entitled learners)", responses=Obj("Recording"))
    def get(self, request, pk):
        lc = LiveClass.objects.filter(pk=pk, course__deleted_at__isnull=True).select_related("course__teacher").first()
        if not lc or not lc.recording_url:
            raise NotFound("No recording available.")
        if lc.course_id not in _entitled_course_ids(request.user) and not catalog_services.can_manage_course(request.user, lc.course, content=False):
            raise NotFound("No recording available.")
        return Response({"recording_url": lc.recording_url})


class CalendarLinkView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Live classes"], summary="Private ICS calendar feed URL for my live classes (contains no meeting links)", responses=Obj("CalendarLink"))
    def get(self, request):
        token = services.calendar_token(request.user)
        return Response({"url": request.build_absolute_uri(f"/api/v1/calendar/{token}.ics")})


class CalendarFeedView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["Live classes"], summary="ICS feed (token in URL is the credential)", responses={200: bytes})
    def get(self, request, token):
        user = services.user_from_calendar_token(token)
        if not user:
            raise NotFound("Calendar not found.")
        ids = set(_entitled_course_ids(user)) | set(Course.objects.filter(Q(teacher=user) | Q(staff__user=user)).values_list("pk", flat=True))
        classes = LiveClass.objects.filter(course_id__in=ids, course__deleted_at__isnull=True, start_at__gte=timezone.now() - timezone.timedelta(days=30)).select_related("course")[:500]
        r = HttpResponse(services.build_ics(classes), content_type="text/calendar; charset=utf-8")
        r["Cache-Control"] = "private, no-store"
        return r
