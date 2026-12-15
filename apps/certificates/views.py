from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authentication import OptionalJWTAuthentication
from apps.common.audit import log_action
from apps.common.exceptions import NotFound
from apps.common.permissions import IsApprovedTeacher, require
from apps.common.throttling import throttled
from apps.enrollments.models import Enrollment

from . import services
from .models import Certificate, CertificateTemplate
from .serializers import (AdminCertificateSerializer, BulkIssueSerializer, CertificateSerializer, IssueSerializer, ReasonSerializer, TemplateSerializer,
                          VerificationSerializer)


# ------------------------------------------------------------------ student / public
@extend_schema(tags=["certificates"], responses=CertificateSerializer(many=True))
class MyCertificatesView(generics.ListAPIView):
    serializer_class = CertificateSerializer
    pagination_class = None

    def get_queryset(self):
        return Certificate.objects.filter(user=self.request.user).exclude(status="superseded")


def _own(request, pk) -> Certificate:
    c = Certificate.objects.filter(pk=pk, user=request.user).first()
    if not c:
        raise NotFound()
    return c


@extend_schema(tags=["certificates"], responses={200: dict})
class CertificateLinkedInView(APIView):
    def get(self, request, pk):
        c = _own(request, pk)
        if c.status != "active":
            raise NotFound()
        return Response(services.linkedin_share(c))


@extend_schema(tags=["certificates"], responses={200: VerificationSerializer})
@throttled("certificate_verify")
class VerifyCertificateView(APIView):
    authentication_classes = [OptionalJWTAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, code):
        return Response(services.verify(code))


# ------------------------------------------------------------------ teacher (read only)
@extend_schema(tags=["teacher-certificates"], responses=AdminCertificateSerializer(many=True))
class TeacherCertificatesView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("certificate.view")]
    serializer_class = AdminCertificateSerializer
    filterset_fields = ["course", "status"]

    def get_queryset(self):
        u = self.request.user
        return Certificate.objects.filter(course__teacher=u).select_related("user")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "staff": True}


# ------------------------------------------------------------------ admin
@extend_schema(tags=["admin-certificates"], responses=AdminCertificateSerializer(many=True))
class AdminCertificateListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("certificate.view")]
    serializer_class = AdminCertificateSerializer
    filterset_fields = ["course", "status", "user"]
    search_fields = ["number", "holder_name", "user__email", "course_title", "verification_code"]
    ordering = ["-issued_at"]

    def get_queryset(self):
        return Certificate.objects.select_related("user")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "staff": True}


@extend_schema(tags=["admin-certificates"], request=IssueSerializer, responses={201: AdminCertificateSerializer})
class AdminCertificateIssueView(APIView):
    permission_classes = [IsAuthenticated, require("certificate.issue")]

    def post(self, request):
        ser = IssueSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        enr = Enrollment.objects.filter(pk=ser.validated_data["enrollment_id"]).select_related("user", "course__teacher").first()
        if not enr:
            raise NotFound("Enrollment not found.")
        cert = services.issue_manual(request.user, enr, ser.validated_data["reason"])
        return Response(AdminCertificateSerializer(cert, context={"request": request, "staff": True}).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["admin-certificates"], request=BulkIssueSerializer, responses={200: dict})
class AdminCertificateBulkIssueView(APIView):
    permission_classes = [IsAuthenticated, require("certificate.issue")]

    def post(self, request):
        ser = BulkIssueSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        qs = Enrollment.objects.filter(course_id=d["course_id"]).select_related("user", "course__teacher")
        if d.get("enrollment_ids"):
            qs = qs.filter(pk__in=d["enrollment_ids"])
        if d["only_completed"]:
            qs = qs.filter(status="completed")
        result = services.bulk_issue(request.user, list(qs[:1000]), d["reason"])
        log_action(request.user, "certificate.bulk_issue", None, course=d["course_id"], issued=len(result["issued"]), skipped=len(result["skipped"]))
        return Response(result)


def _cert(pk):
    c = Certificate.objects.filter(pk=pk).select_related("user", "enrollment__user", "enrollment__course__teacher").first()
    if not c:
        raise NotFound()
    return c


@extend_schema(tags=["admin-certificates"], request=ReasonSerializer, responses={200: AdminCertificateSerializer})
class AdminCertificateRevokeView(APIView):
    permission_classes = [IsAuthenticated, require("certificate.revoke")]

    def post(self, request, pk):
        ser = ReasonSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        c = services.revoke(request.user, _cert(pk), ser.validated_data["reason"])
        return Response(AdminCertificateSerializer(c, context={"request": request, "staff": True}).data)


@extend_schema(tags=["admin-certificates"], request=ReasonSerializer, responses={201: AdminCertificateSerializer})
class AdminCertificateReissueView(APIView):
    permission_classes = [IsAuthenticated, require("certificate.issue")]

    def post(self, request, pk):
        ser = ReasonSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        c = services.reissue(request.user, _cert(pk), ser.validated_data["reason"])
        return Response(AdminCertificateSerializer(c, context={"request": request, "staff": True}).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["admin-certificates"])
class AdminTemplateListCreateView(generics.ListCreateAPIView):
    serializer_class = TemplateSerializer
    queryset = CertificateTemplate.objects.all().order_by("-is_default", "name")
    pagination_class = None

    def get_permissions(self):
        return [IsAuthenticated(), require("certificate_template.create" if self.request.method == "POST" else "certificate_template.view")()]

    @transaction.atomic
    def perform_create(self, ser):
        if ser.validated_data.get("is_default"):
            CertificateTemplate.objects.filter(is_default=True).update(is_default=False)
        t = ser.save()
        log_action(self.request.user, "certificate_template.create", t)


@extend_schema(tags=["admin-certificates"])
class AdminTemplateDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = TemplateSerializer
    queryset = CertificateTemplate.objects.all()
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        code = {"GET": "certificate_template.view", "PATCH": "certificate_template.update", "DELETE": "certificate_template.delete"}.get(self.request.method, "certificate_template.view")
        return [IsAuthenticated(), require(code)()]

    @transaction.atomic
    def perform_update(self, ser):
        if ser.validated_data.get("is_default"):
            CertificateTemplate.objects.filter(is_default=True).exclude(pk=ser.instance.pk).update(is_default=False)
        ser.save()
        log_action(self.request.user, "certificate_template.update", ser.instance)

    def perform_destroy(self, inst):
        log_action(self.request.user, "certificate_template.delete", inst)
        inst.delete()
