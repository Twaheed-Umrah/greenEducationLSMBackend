from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.exceptions import Forbidden, NotFound, ServiceError
from apps.common.models import ExportJob
from apps.common.permissions import IsApprovedTeacher, require
from apps.common.throttling import throttled
from apps.engagement.serializers import passthrough
from apps.rbac.services import user_has_perm

from . import dashboards, registry, services
from .models import ScheduledReport
from .serializers import ExportJobSerializer, ExportRequestSerializer, ScheduledReportSerializer

Obj = passthrough
RANGE = [OpenApiParameter("from", str, description="YYYY-MM-DD (default: 29 days ago)"), OpenApiParameter("to", str, description="YYYY-MM-DD (default: today)"),
         OpenApiParameter("course", int), OpenApiParameter("limit", int)]
ADMIN = [IsAuthenticated, require("report.view")]
TEACHER = [IsAuthenticated, IsApprovedTeacher]


def _can(user, key):
    """Financial reports need finance.view in addition to report.view."""
    return not registry.REPORTS[key].sensitive or user_has_perm(user, "finance.view")


def _result(key, scope, request):
    p = registry.parse_params(request.query_params)
    cols, rows = registry.run(key, scope, p)
    return {"report": key, "title": registry.REPORTS[key].title, "range": {"from": p.start.date().isoformat(), "to": (p.end - timezone.timedelta(days=1)).date().isoformat()},
            "columns": cols, "rows": [[registry.jsonable(c) for c in r] for r in rows], "count": len(rows)}


# ------------------------------------------------------------------ dashboards
class AdminDashboardView(APIView):
    permission_classes = [IsAuthenticated, require("report.view")]

    @extend_schema(tags=["Admin: reports"], summary="Dashboard KPIs (revenue figures only with finance.view)", responses=Obj("AdminDashboard"))
    def get(self, request):
        return Response(dashboards.admin_dashboard(sensitive=user_has_perm(request.user, "finance.view")))


class TeacherDashboardView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: reports"], summary="Teacher dashboard", responses=Obj("TeacherDashboard"))
    def get(self, request):
        return Response(dashboards.teacher_dashboard(request.user))


# ------------------------------------------------------------------ report catalogue / run
class AdminReportListView(APIView):
    permission_classes = ADMIN

    @extend_schema(tags=["Admin: reports"], summary="Available reports", responses=Obj("ReportCatalogue"))
    def get(self, request):
        return Response([{"key": r.key, "title": r.title, "description": r.description} for r in registry.REPORTS.values() if _can(request.user, r.key)])


class AdminReportRunView(APIView):
    permission_classes = ADMIN

    @extend_schema(tags=["Admin: reports"], summary="Run a report (JSON)", parameters=RANGE, responses=Obj("ReportResult"))
    def get(self, request, key):
        if key not in registry.REPORTS:
            raise NotFound("Unknown report.")
        if not _can(request.user, key):
            raise Forbidden("You do not have permission to view financial reports.", "permission_denied")
        return Response(_result(key, None, request))


class TeacherReportListView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: reports"], summary="Available reports (scoped to my courses)", responses=Obj("ReportCatalogue"))
    def get(self, request):
        return Response([{"key": r.key, "title": r.title, "description": r.description} for r in registry.REPORTS.values() if r.teacher])


class TeacherReportRunView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: reports"], summary="Run a report for my courses", parameters=RANGE, responses=Obj("ReportResult"))
    def get(self, request, key):
        if key not in registry.REPORTS or not registry.REPORTS[key].teacher:
            raise NotFound("Unknown report.")
        if p := request.query_params.get("course"):
            from apps.catalog.views_teacher import own_course_or_404

            own_course_or_404(request.user, int(p) if p.isdigit() else 0, content=False)
        return Response(_result(key, request.user, request))


# ------------------------------------------------------------------ exports
@throttled("bulk", methods=("POST",))
class AdminExportView(APIView):
    permission_classes = ADMIN

    @extend_schema(tags=["Admin: reports"], summary="Queue an export of a report (csv|xlsx|pdf)", request=ExportRequestSerializer, responses={202: ExportJobSerializer})
    def post(self, request, key):
        if key not in registry.REPORTS:
            raise NotFound("Unknown report.")
        if not _can(request.user, key):
            raise Forbidden("You do not have permission to export financial reports.", "permission_denied")
        ser = ExportRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        job = services.request_export(request.user, key, ser.validated_data["fmt"], ser.validated_data["params"], scope_teacher=False)
        job.refresh_from_db()
        return Response(ExportJobSerializer(job, context={"request": request}).data, status=status.HTTP_202_ACCEPTED)


@throttled("bulk", methods=("POST",))
class TeacherExportView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: reports"], summary="Queue an export of one of my reports", request=ExportRequestSerializer, responses={202: ExportJobSerializer})
    def post(self, request, key):
        ser = ExportRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if c := ser.validated_data["params"].get("course"):
            from apps.catalog.views_teacher import own_course_or_404

            own_course_or_404(request.user, int(c) if c.isdigit() else 0, content=False)
        job = services.request_export(request.user, key, ser.validated_data["fmt"], ser.validated_data["params"], scope_teacher=True)
        job.refresh_from_db()
        return Response(ExportJobSerializer(job, context={"request": request}).data, status=status.HTTP_202_ACCEPTED)


class _ExportList(generics.ListAPIView):
    serializer_class = ExportJobSerializer

    def get_queryset(self):
        return ExportJob.objects.filter(requested_by=self.request.user).order_by("-created_at")


class AdminExportListView(_ExportList):
    permission_classes = ADMIN

    @extend_schema(tags=["Admin: reports"], summary="My export jobs")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class TeacherExportListView(_ExportList):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: reports"], summary="My export jobs")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class _ExportDetail(APIView):
    @extend_schema(tags=["Reports"], summary="Export job status and (while ready) a signed download URL; owner only", responses=ExportJobSerializer)
    def get(self, request, pk):
        j = ExportJob.objects.filter(pk=pk, requested_by=request.user).first()
        if not j:
            raise NotFound("Export not found.")
        return Response(ExportJobSerializer(j, context={"request": request}).data)


class AdminExportDetailView(_ExportDetail):
    permission_classes = ADMIN


class TeacherExportDetailView(_ExportDetail):
    permission_classes = TEACHER


# ------------------------------------------------------------------ scheduled reports (admin)
class ScheduledListView(generics.ListCreateAPIView):
    serializer_class = ScheduledReportSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("report.view" if self.request.method == "GET" else "report.create")()]

    def get_queryset(self):
        return ScheduledReport.objects.all().order_by("-created_at")

    @extend_schema(tags=["Admin: reports"], summary="Scheduled email reports")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: reports"], summary="Schedule a report (recipients must be active staff; financial reports need finance.view)")
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if not _can(request.user, ser.validated_data["report"]):
            raise Forbidden("You do not have permission to schedule financial reports.", "permission_denied")
        sr = ser.save(created_by=request.user)
        log_action(request.user, "report.schedule", sr, report=sr.report)
        return Response(self.get_serializer(sr).data, status=status.HTTP_201_CREATED)


class ScheduledDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("report.view" if self.request.method == "GET" else ("report.delete" if self.request.method == "DELETE" else "report.update"))()]

    def _get(self, pk):
        s = ScheduledReport.objects.filter(pk=pk).first()
        if not s:
            raise NotFound("Scheduled report not found.")
        return s

    @extend_schema(tags=["Admin: reports"], responses=ScheduledReportSerializer)
    def get(self, request, pk):
        return Response(ScheduledReportSerializer(self._get(pk)).data)

    @extend_schema(tags=["Admin: reports"], request=ScheduledReportSerializer, responses=ScheduledReportSerializer)
    def patch(self, request, pk):
        s = self._get(pk)
        ser = ScheduledReportSerializer(s, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        if not _can(request.user, ser.validated_data.get("report", s.report)):
            raise Forbidden("You do not have permission to schedule financial reports.", "permission_denied")
        ser.save()
        log_action(request.user, "report.schedule.update", s)
        return Response(ser.data)

    @extend_schema(tags=["Admin: reports"], responses={204: None})
    def delete(self, request, pk):
        s = self._get(pk)
        log_action(request.user, "report.schedule.delete", s)
        s.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
