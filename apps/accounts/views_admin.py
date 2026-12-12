from django.db.models import Count, Q
from django.utils.dateparse import parse_date
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.context import client_ip
from apps.common.exceptions import NotFound, ServiceError
from apps.common.exports import export_response
from apps.common.models import AuditLog
from apps.common.permissions import require
from apps.common.throttling import throttled
from apps.engagement.serializers import passthrough
from apps.rbac.services import permission_codes

from . import services, services_admin as S
from .models import AccountDeletionRequest, TeacherDocument, TeacherInvitation, TeacherProfile, User
from .serializers_admin import (AdminTeacherListSerializer, AdminUserCreateSerializer, AdminUserListSerializer, AdminUserUpdateSerializer, DeletionRequestSerializer, DocumentSerializer,
                                ImpersonateSerializer, InvitationSerializer, InviteCreateSerializer, ReasonSerializer, VerifySerializer)

Obj = passthrough


def P(*codes):
    return [IsAuthenticated, require(*codes)]


def _users(request):
    p = request.query_params
    qs = User.objects.exclude(status="deleted")
    if p.get("q", "").strip():
        q = p["q"].strip()
        qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q) | Q(mobile__icontains=q))
    for f in ("role", "status"):
        if p.get(f):
            qs = qs.filter(**{f: p[f]})
    if p.get("verified") in ("true", "false"):
        qs = qs.filter(email_verified_at__isnull=p["verified"] == "false")
    for key, lookup in (("joined_from", "date_joined__date__gte"), ("joined_to", "date_joined__date__lte")):
        if p.get(key):
            d = parse_date(p[key])
            if not d:
                raise ServiceError(f"'{key}' must be YYYY-MM-DD.", "validation_error", 400)
            qs = qs.filter(**{lookup: d})
    order = p.get("ordering", "-date_joined")
    if order.lstrip("-") not in ("date_joined", "name", "email", "last_login"):
        raise ServiceError("Invalid ordering.", "validation_error", 400)
    return qs.order_by(order, "-id")


FILTERS = [OpenApiParameter(n, str) for n in ("q", "role", "status", "verified", "joined_from", "joined_to", "ordering")]


class UsersView(generics.ListCreateAPIView):
    serializer_class = AdminUserListSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("user.view" if self.request.method == "GET" else "user.create")()]

    def get_queryset(self):
        return _users(self.request)

    @extend_schema(tags=["Admin: users"], summary="Search/filter users", parameters=FILTERS)
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: users"], summary="Create a user (no password is set; a reset code is mailed to the person)", request=AdminUserCreateSerializer, responses={201: AdminUserListSerializer})
    def post(self, request):
        ser = AdminUserCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(AdminUserListSerializer(S.create_user(request.user, **ser.validated_data)).data, status=status.HTTP_201_CREATED)


class UserDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require({"GET": "user.view", "DELETE": "user.delete"}.get(self.request.method, "user.update"))()]

    @extend_schema(tags=["Admin: users"], summary="User detail with enrolments, certificates, payment summary, sessions", responses=Obj("AdminUserDetail"))
    def get(self, request, pk):
        from apps.certificates.models import Certificate
        from apps.commerce.models import Order
        from apps.enrollments.models import Enrollment

        u = S.get_user(pk)
        orders = Order.objects.filter(user=u)
        data = dict(AdminUserListSerializer(u).data)
        prof = getattr(u, "profile", None)
        data.update({
            "profile": {"country": prof.country, "state": prof.state, "language": prof.language, "timezone": prof.timezone} if prof else {},
            "roles": sorted(permission_codes(u)) if request.query_params.get("permissions") else [],
            "enrollments": list(Enrollment.objects.filter(user=u).order_by("-created_at").values("id", "course_id", "course__title", "status", "progress_percent", "source", "expires_at", "completed_at")[:50]),
            "certificates": list(Certificate.objects.filter(user=u).order_by("-issued_at").values("id", "number", "course_title", "status", "issued_at")[:50]),
            "payments": orders.aggregate(orders=Count("id"), paid=Count("id", filter=Q(status__in=("paid", "partially_refunded", "refunded")))),
            "active_sessions": u.sessions.filter(revoked_at__isnull=True).count(),
            "two_factor": bool(getattr(getattr(u, "two_factor", None), "confirmed_at", None)),
        })
        return Response(data)

    @extend_schema(tags=["Admin: users"], summary="Edit name/email/mobile (changing email revokes sessions)", request=AdminUserUpdateSerializer, responses=AdminUserListSerializer)
    def patch(self, request, pk):
        ser = AdminUserUpdateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(AdminUserListSerializer(S.update_user(request.user, S.get_user(pk), ser.validated_data)).data)

    @extend_schema(tags=["Admin: users"], summary="Delete (anonymise) a non-admin account; orders/certificates/audit stay intact", request=ReasonSerializer, responses={204: None})
    def delete(self, request, pk):
        S.delete_user(request.user, S.get_user(pk), request.data.get("reason", ""))
        return Response(status=status.HTTP_204_NO_CONTENT)


class _UserAction(APIView):
    perm = "user.update"
    summary = ""

    def get_permissions(self):
        return [IsAuthenticated(), require(self.perm)()]

    def act(self, request, user):
        raise NotImplementedError

    def post(self, request, pk):
        u = S.get_user(pk)
        self.act(request, u)
        u.refresh_from_db()
        return Response(AdminUserListSerializer(u).data)


def action(cls_name, perm, summary, fn, body=ReasonSerializer):
    def act(self, request, user):
        fn(request, user)

    cls = type(cls_name, (_UserAction,), {"perm": perm, "act": act})
    cls.post = extend_schema(tags=["Admin: users"], summary=summary, request=body, responses=AdminUserListSerializer)(cls.post)
    return cls


BlockView = action("BlockView", "user.block", "Block (reason required; sessions revoked)", lambda r, u: S.block_user(r.user, u, r.data.get("reason")))
UnblockView = action("UnblockView", "user.unblock", "Unblock / reactivate", lambda r, u: S.unblock_user(r.user, u), None)
DeactivateView = action("DeactivateView", "user.deactivate", "Deactivate (reason required; sessions revoked)", lambda r, u: S.deactivate_user(r.user, u, r.data.get("reason")))
ForceLogoutView = action("ForceLogoutView", "user.force_logout", "Force logout everywhere", lambda r, u: S.force_logout(r.user, u), None)
ResetPasswordView = action("ResetPasswordView", "user.reset_password", "Email the user a password-reset code (never shown to staff); sessions revoked", lambda r, u: S.trigger_password_reset(r.user, u), None)


class VerifyContactView(_UserAction):
    perm = "user.verify"

    @extend_schema(tags=["Admin: users"], summary="Manually verify email or mobile", request=VerifySerializer, responses=AdminUserListSerializer)
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, request, user):
        ser = VerifySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        S.verify_contact(request.user, user, ser.validated_data["which"])


@throttled("admin_sensitive")
class ImpersonateView(APIView):
    permission_classes = P("user.impersonate")

    @extend_schema(tags=["Admin: users"], summary="Support impersonation: reason required, short-lived access token only, audited, never admins", request=ImpersonateSerializer, responses=Obj("ImpersonationToken"))
    def post(self, request, pk):
        ser = ImpersonateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        meta = {"ip": client_ip(request), "device": request.META.get("HTTP_USER_AGENT", "")[:200]}
        return Response(S.impersonate(request.user, S.get_user(pk), ser.validated_data["reason"], meta), status=status.HTTP_201_CREATED)


class UserActivityView(APIView):
    permission_classes = P("audit.view")

    @extend_schema(tags=["Admin: users"], summary="Audit trail (as actor or target) and recent logins of a user", responses=Obj("UserActivity"))
    def get(self, request, pk):
        u = S.get_user(pk)
        audit = AuditLog.objects.filter(Q(actor=u) | Q(target_type="user", target_id=str(u.pk))).values("id", "action", "created_at", "ip_address", "target_repr")[:100]
        logins = u.login_history.values("success", "reason", "ip_address", "created_at")[:50]
        return Response({"audit": list(audit), "logins": list(logins)})


class UserOrdersView(generics.ListAPIView):
    permission_classes = P("order.view")

    @extend_schema(tags=["Admin: users"], summary="A user's payment history", responses=Obj("Order")(many=True))
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_serializer_class(self):
        from rest_framework import serializers as s

        class O(s.Serializer):
            number = s.CharField()
            status = s.CharField()
            total = s.DecimalField(max_digits=12, decimal_places=2)
            currency = s.CharField()
            paid_at = s.DateTimeField()
            created_at = s.DateTimeField()

        return O

    def get_queryset(self):
        from apps.commerce.models import Order

        return Order.objects.filter(user=S.get_user(self.kwargs["pk"])).order_by("-created_at")


class UserExportView(APIView):
    permission_classes = P("user.export")

    @extend_schema(tags=["Admin: users"], summary="Export the filtered user list (csv|xlsx); contains no secrets", parameters=FILTERS + [OpenApiParameter("fmt", str)], responses={200: bytes})
    def get(self, request):
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        from apps.common.audit import log_action

        rows = [[u.pk, u.name, u.email, u.mobile, u.role, u.status, u.date_joined.date().isoformat()] for u in _users(request)[:50000]]
        log_action(request.user, "user.export", None, rows=len(rows))
        return export_response(fmt, ["ID", "Name", "Email", "Mobile", "Role", "Status", "Joined"], rows, "users", "Users")


@throttled("bulk")
class UserImportView(APIView):
    permission_classes = P("user.import")
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(tags=["Admin: users"], summary="Bulk CSV import (name,email[,mobile][,role]); dry_run=true (default) only validates", request=Obj("ImportIn"), responses=Obj("ImportResult"))
    def post(self, request):
        f = request.FILES.get("file")
        if not f:
            raise ServiceError("Upload a CSV as 'file'.", "file_required", 400)
        return Response(S.import_users(request.user, f, dry_run=str(request.data.get("dry_run", "true")).lower() != "false"))


# ------------------------------------------------------------------ teachers
class TeachersView(generics.ListAPIView):
    permission_classes = P("teacher.view")
    serializer_class = AdminTeacherListSerializer

    @extend_schema(tags=["Admin: teachers"], summary="Teachers and applications", parameters=[OpenApiParameter("approval_status", str), OpenApiParameter("q", str)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        p = self.request.query_params
        qs = TeacherProfile.objects.select_related("user").exclude(user__status="deleted").annotate(
            courses=Count("user__courses", filter=Q(user__courses__deleted_at__isnull=True), distinct=True),
            students=Count("user__courses__enrollments__user", distinct=True)).order_by("-created_at")
        if p.get("approval_status"):
            qs = qs.filter(approval_status=p["approval_status"])
        if p.get("q"):
            qs = qs.filter(Q(user__name__icontains=p["q"]) | Q(user__email__icontains=p["q"]))
        return qs


class TeacherDetailView(APIView):
    permission_classes = P("teacher.view")

    @extend_schema(tags=["Admin: teachers"], summary="Teacher detail: profile, documents (signed URLs), agreements, masked payout details, performance", responses=Obj("AdminTeacher"))
    def get(self, request, pk):
        from apps.catalog.models import Course
        from apps.payouts.services import bank_snapshot

        u, tp = S._teacher(pk)
        courses = Course.objects.filter(teacher=u, deleted_at__isnull=True)
        return Response({**AdminTeacherListSerializer(TeacherProfile.objects.filter(pk=tp.pk).select_related("user").annotate(courses=Count("user__courses"), students=Count("user__courses__enrollments__user", distinct=True)).first()).data,
                         "headline": tp.headline, "bio": tp.bio, "experience_years": tp.experience_years, "qualifications": tp.qualifications,
                         "documents": DocumentSerializer(u.documents.all(), many=True, context={"request": request}).data,
                         "agreements": list(u.agreements.values("version", "accepted_at")),
                         "payout_details": bank_snapshot(tp) if request.user.pk and permission_codes(request.user) & {"finance.view_sensitive", "payout.view"} else None,
                         "course_summary": courses.aggregate(total=Count("id"), published=Count("id", filter=Q(status="published")))})


class _TeacherDecision(APIView):
    perm, decision = "", ""

    def get_permissions(self):
        return [IsAuthenticated(), require(self.perm)()]

    def post(self, request, pk):
        S.decide_teacher(request.user, pk, self.decision, request.data.get("note") or request.data.get("reason") or "")
        return TeacherDetailView().get(request, pk)


def decision_view(name, perm, decision, summary):
    cls = type(name, (_TeacherDecision,), {"perm": perm, "decision": decision})
    cls.post = extend_schema(tags=["Admin: teachers"], summary=summary, request=Obj("NoteIn"), responses=Obj("AdminTeacher"))(cls.post)
    return cls


TeacherApproveView = decision_view("TeacherApproveView", "teacher.approve", "approve", "Approve an application")
TeacherRejectView = decision_view("TeacherRejectView", "teacher.reject", "reject", "Reject with a reason")
TeacherSuspendView = decision_view("TeacherSuspendView", "teacher.suspend", "suspend", "Suspend (reason required; sessions revoked)")
TeacherReactivateView = decision_view("TeacherReactivateView", "teacher.suspend", "reactivate", "Reactivate a suspended teacher")


class TeacherCommissionView(APIView):
    permission_classes = P("teacher.commission")

    @extend_schema(tags=["Admin: teachers"], summary="Set the teacher's platform commission % (null = platform default); applies to future sales", request=Obj("CommissionIn"), responses=Obj("Commission"))
    def put(self, request, pk):
        tp = S.set_commission(request.user, pk, request.data.get("commission_percent"))
        return Response({"commission_percent": None if tp.commission_percent is None else str(tp.commission_percent)})


class DocumentReviewView(APIView):
    permission_classes = P("teacher.documents")

    @extend_schema(tags=["Admin: teachers"], summary="Approve/reject a KYC document (reason required to reject)", request=Obj("DocReview"), responses=Obj("Doc"))
    def post(self, request, doc_id):
        d = S.review_document(request.user, doc_id, request.data.get("decision", ""), request.data.get("note", ""))
        return Response({"id": d.pk, "status": d.status})


class InvitationsView(generics.ListCreateAPIView):
    serializer_class = InvitationSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("teacher.invite" if self.request.method == "POST" else "teacher.view")()]

    def get_queryset(self):
        return TeacherInvitation.objects.all().order_by("-created_at")

    @extend_schema(tags=["Admin: teachers"], summary="Teacher invitations")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: teachers"], summary="Invite a teacher by email (the link is only emailed, never returned)", request=InviteCreateSerializer, responses={201: InvitationSerializer})
    def post(self, request):
        ser = InviteCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        inv, _ = services.invite_teacher(request.user, ser.validated_data["email"], ser.validated_data["name"], ser.validated_data.get("commission_percent"))
        return Response(InvitationSerializer(inv).data, status=status.HTTP_201_CREATED)


class InvitationRevokeView(APIView):
    permission_classes = P("teacher.invite")

    @extend_schema(tags=["Admin: teachers"], summary="Revoke a pending invitation", request=None, responses=InvitationSerializer)
    def post(self, request, pk):
        return Response(InvitationSerializer(S.revoke_invitation(request.user, pk)).data)


# ------------------------------------------------------------------ deletion queue
class DeletionQueueView(generics.ListAPIView):
    permission_classes = P("user.view")
    serializer_class = DeletionRequestSerializer

    @extend_schema(tags=["Admin: users"], summary="Pending account-deletion requests (grace period running)")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        return AccountDeletionRequest.objects.filter(cancelled_at__isnull=True, processed_at__isnull=True).select_related("user").order_by("scheduled_for")


class DeletionProcessView(APIView):
    permission_classes = P("user.delete")

    @extend_schema(tags=["Admin: users"], summary="Anonymise now instead of waiting for the grace period", request=None, responses={204: None})
    def post(self, request, pk):
        S.process_deletion_now(request.user, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeletionCancelView(APIView):
    permission_classes = P("user.update")

    @extend_schema(tags=["Admin: users"], summary="Cancel a pending deletion on the user's behalf", request=None, responses={204: None})
    def post(self, request, pk):
        S.cancel_deletion_request(request.user, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ImpersonationLogView(generics.ListAPIView):
    permission_classes = P("audit.view")

    def get_serializer_class(self):
        from rest_framework import serializers as s

        class I(s.Serializer):
            id = s.IntegerField()
            admin = s.SerializerMethodField()
            target = s.SerializerMethodField()
            reason = s.CharField()
            created_at = s.DateTimeField()
            ended_at = s.DateTimeField()

            def get_admin(self, o):
                return {"id": o.admin_id, "name": o.admin.name}

            def get_target(self, o):
                return {"id": o.target_id, "name": o.target.name}

        return I

    @extend_schema(tags=["Admin: users"], summary="Impersonation history (who, whom, when, why)")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        from .models import ImpersonationSession

        return ImpersonationSession.objects.select_related("admin", "target").order_by("-created_at")


class ImpersonationEndView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Admin: users"], summary="End the current impersonation session (call with the impersonation access token)", request=None, responses={204: None})
    def post(self, request):
        sid = request.auth.get("sid") if request.auth else None
        if not (request.auth and request.auth.get("imp")):
            raise NotFound("This is not an impersonation session.")
        services.end_impersonation(sid, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
