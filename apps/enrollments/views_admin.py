"""Admin enrollment management. Every mutation goes through enrollments.services (locks, events, audit)."""
import csv
import io

from django.db.models import Q
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.catalog.models import Course
from apps.common.audit import log_action
from apps.common.exceptions import NotFound, ServiceError
from apps.common.permissions import require
from apps.common.throttling import throttled
from apps.common.uploads import validate_upload
from apps.engagement.notifications import notify

from . import services
from .models import Enrollment, EnrollmentEvent
from .serializers import display_status, passthrough

TAGS = ["Admin: enrollments"]
BULK_MAX_ROWS = 1000
BULK_MAX_BYTES = 2 * 1024 * 1024


class AdminEnrollmentSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()
    course = serializers.SerializerMethodField()
    display_status = serializers.SerializerMethodField()

    class Meta:
        model = Enrollment
        fields = ("id", "user", "course", "status", "display_status", "source", "reason", "progress_percent", "expires_at", "completed_at", "last_accessed_at", "created_at")

    def get_user(self, e):
        return {"id": e.user_id, "name": e.user.name, "email": e.user.email}

    def get_course(self, e):
        return {"id": e.course_id, "slug": e.course.slug, "title": e.course.title}

    def get_display_status(self, e):
        return display_status(e)


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = EnrollmentEvent
        fields = ("id", "action", "actor_id", "reason", "meta", "created_at")


def _user(ref):
    ref = str(ref or "").strip()
    u = User.objects.filter(pk=int(ref)).first() if ref.isdigit() else User.objects.filter(email__iexact=ref).first()
    if not u:
        raise ServiceError("User not found.", "user_not_found", 404)
    return u


def _course(ref):
    ref = str(ref or "").strip()
    c = Course.objects.filter(pk=int(ref), deleted_at__isnull=True).first() if ref.isdigit() else Course.objects.filter(slug=ref, deleted_at__isnull=True).first()
    if not c:
        raise ServiceError("Course not found.", "course_not_found", 404)
    return c


class EnrollmentListCreateView(generics.ListCreateAPIView):
    serializer_class = AdminEnrollmentSerializer

    def get_permissions(self):
        return [require("enrollment.create" if self.request.method == "POST" else "enrollment.view")()]

    @extend_schema(tags=TAGS, summary="List enrollments", parameters=[OpenApiParameter(n, str) for n in ("course", "user", "status", "source", "q", "expiring_before")])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        p = self.request.query_params
        qs = Enrollment.objects.select_related("user", "course")
        if p.get("course", "").isdigit():
            qs = qs.filter(course_id=int(p["course"]))
        if p.get("user", "").isdigit():
            qs = qs.filter(user_id=int(p["user"]))
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("source"):
            qs = qs.filter(source=p["source"])
        if p.get("q"):
            qs = qs.filter(Q(user__email__icontains=p["q"][:100]) | Q(user__name__icontains=p["q"][:100]) | Q(course__title__icontains=p["q"][:100]))
        if p.get("expiring_before"):
            d = parse_datetime(p["expiring_before"])
            if not d:
                raise ServiceError("expiring_before must be an ISO datetime.", "invalid_filter", 400)
            qs = qs.filter(expires_at__lte=d)
        return qs.order_by("-created_at", "-id")

    @extend_schema(tags=TAGS, summary="Manually enroll a user (idempotent)")
    def post(self, request):
        d = request.data
        user, course = _user(d.get("user")), _course(d.get("course"))
        reason = (d.get("reason") or "").strip()
        if not reason:
            raise ServiceError("A reason is required.", "reason_required", 400)
        expires = None
        if d.get("expires_at"):
            expires = parse_datetime(str(d["expires_at"]))
            if not expires:
                raise ServiceError("expires_at must be an ISO datetime.", "invalid_expiry", 400)
        enr, created = services.enroll(user, course, "admin", actor=request.user, reason=reason, expires_at=expires, allow_unpublished=True)
        if created:
            log_action(request.user, "enrollment.create", enr, reason=reason)
            notify(user, "enrollment_confirmed", {"course": course.title}, dedupe_key=f"enrolled:{enr.pk}")
        return Response(AdminEnrollmentSerializer(enr).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class EnrollmentDetailView(APIView):
    permission_classes = [require("enrollment.view")]

    @extend_schema(tags=TAGS, summary="Enrollment with its event history", responses=passthrough("EnrollmentResult"))
    def get(self, request, pk):
        e = Enrollment.objects.select_related("user", "course").filter(pk=pk).first()
        if not e:
            raise NotFound("Enrollment not found.")
        return Response({**AdminEnrollmentSerializer(e).data, "events": EventSerializer(e.events.all()[:100], many=True).data})


def _enrollment(pk):
    e = Enrollment.objects.filter(pk=pk).first()
    if not e:
        raise NotFound("Enrollment not found.")
    return e


class EnrollmentExtendView(APIView):
    permission_classes = [require("enrollment.extend")]

    @extend_schema(tags=TAGS, summary="Extend access by days or to a date", request=passthrough("EnrollmentAction"), responses=passthrough("EnrollmentResult"))
    def post(self, request, pk):
        d = request.data
        until = parse_datetime(str(d["until"])) if d.get("until") else None
        if d.get("until") and not until:
            raise ServiceError("until must be an ISO datetime.", "invalid_extension", 400)
        days = d.get("days")
        if days is not None and (not str(days).isdigit() or not 1 <= int(days) <= 3650):
            raise ServiceError("days must be between 1 and 3650.", "invalid_extension", 400)
        enr = services.extend_access(request.user, _enrollment(pk), days=days, until=until, reason=(d.get("reason") or "").strip())
        return Response({"id": enr.pk, "status": enr.status, "expires_at": enr.expires_at})


class EnrollmentRevokeView(APIView):
    permission_classes = [require("enrollment.revoke")]

    @extend_schema(tags=TAGS, summary="Revoke an enrollment (reason required)", request=passthrough("EnrollmentAction"), responses=passthrough("EnrollmentResult"))
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise ServiceError("A reason is required.", "reason_required", 400)
        enr = services.revoke(request.user, _enrollment(pk), reason=reason)
        return Response({"id": enr.pk, "status": enr.status})


class EnrollmentTransferView(APIView):
    permission_classes = [require("enrollment.transfer")]

    @extend_schema(tags=TAGS, summary="Transfer an enrollment (progress is carried over)", request=passthrough("EnrollmentAction"), responses=passthrough("EnrollmentResult"))
    def post(self, request, pk):
        new = services.transfer(request.user, _enrollment(pk), _user(request.data.get("to_user")), (request.data.get("reason") or "").strip())
        return Response({"id": new.pk, "user_id": new.user_id, "status": new.status}, status=status.HTTP_201_CREATED)


@throttled("bulk")
class BulkEnrollView(APIView):
    permission_classes = [require("enrollment.bulk")]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(tags=TAGS, summary="Bulk enroll from CSV (columns: email,course[,expires_at]); dry_run=true validates only", request=passthrough("EnrollmentAction"), responses=passthrough("EnrollmentResult"))
    def post(self, request):
        f = request.FILES.get("file")
        if not f:
            raise ServiceError("Upload a CSV file in the 'file' field.", "file_required", 400)
        if f.size > BULK_MAX_BYTES:
            raise ServiceError("The file is too large.", "file_too_large", 400)
        validate_upload(f, "document")
        if not f.name.lower().endswith(".csv"):
            raise ServiceError("Only .csv files are accepted.", "invalid_file", 400)
        dry = str(request.data.get("dry_run", "")).lower() in ("1", "true", "yes")
        reason = (request.data.get("reason") or "Bulk enrollment").strip()[:300]
        try:
            rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
        except (UnicodeDecodeError, csv.Error):
            raise ServiceError("The file is not valid UTF-8 CSV.", "invalid_file", 400)
        if not rows or not {"email", "course"} <= {(k or "").strip().lower() for k in rows[0]}:
            raise ServiceError("The CSV needs the columns: email, course.", "invalid_csv", 400)
        if len(rows) > BULK_MAX_ROWS:
            raise ServiceError(f"At most {BULK_MAX_ROWS} rows per upload.", "too_many_rows", 400)
        results, counts = [], {"enrolled": 0, "already_enrolled": 0, "error": 0}
        for i, raw in enumerate(rows, start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            try:
                user, course = _user(row.get("email")), _course(row.get("course"))
                expires = parse_datetime(row["expires_at"]) if row.get("expires_at") else None
                if row.get("expires_at") and not expires:
                    raise ServiceError("Bad expires_at.", "invalid_expiry", 400)
                if dry:
                    live = Enrollment.objects.filter(user=user, course=course, status__in=services.LIVE).exists()
                    outcome = "already_enrolled" if live else "enrolled"
                else:
                    enr, created = services.enroll(user, course, "bulk", actor=request.user, reason=reason, expires_at=expires, allow_unpublished=True)
                    outcome = "enrolled" if created else "already_enrolled"
                    if created:
                        notify(user, "enrollment_confirmed", {"course": course.title}, dedupe_key=f"enrolled:{enr.pk}")
                counts[outcome] += 1
                results.append({"row": i, "email": row.get("email"), "course": row.get("course"), "result": outcome})
            except ServiceError as exc:
                counts["error"] += 1
                results.append({"row": i, "email": row.get("email"), "course": row.get("course"), "result": "error", "code": exc.code, "message": exc.message})
        if not dry:
            log_action(request.user, "enrollment.bulk", None, rows=len(rows), **counts)
        return Response({"dry_run": dry, "total": len(rows), **counts, "results": results})
