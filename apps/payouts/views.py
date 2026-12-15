from decimal import Decimal

from django.db.models import Count, Sum
from django.utils.dateparse import parse_date
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import NotFound, ServiceError
from apps.common.exports import export_response
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsApprovedTeacher, require
from apps.common.throttling import throttled
from apps.engagement.serializers import passthrough

from . import services
from .models import Payout, TeacherEarning
from .serializers import AdminPayoutSerializer, EarningSerializer, PayoutDetailSerializer, PayoutSerializer

Obj = passthrough
TEACHER = [IsAuthenticated, require("payout.view")]


def _page(request, qs, ser, **ctx):
    pg = StandardPagination()
    return pg.get_paginated_response(ser(pg.paginate_queryset(qs, request), many=True, context=ctx).data)


def _earnings(request):
    p = request.query_params
    qs = TeacherEarning.objects.filter(teacher=request.user).select_related("course").order_by("-created_at", "-id")
    if p.get("status"):
        if p["status"] not in dict(TeacherEarning.Status.choices):
            raise ServiceError("Invalid status.", "validation_error", 400)
        qs = qs.filter(status=p["status"])
    if p.get("course", "").isdigit():
        qs = qs.filter(course_id=int(p["course"]))
    for key, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
        if p.get(key):
            d = parse_date(p[key])
            if not d:
                raise ServiceError(f"'{key}' must be YYYY-MM-DD.", "validation_error", 400)
            qs = qs.filter(**{lookup: d})
    return qs


class EarningSummaryView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: earnings"], summary="Balance: pending (hold window), available, locked in payouts, paid, clawbacks", responses=Obj("EarningSummary"))
    def get(self, request):
        b = services.balance(request.user)
        return Response({k: (str(v) if isinstance(v, Decimal) else v) for k, v in b.items()})


class EarningListView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: earnings"], summary="My earnings (one per sale)", parameters=[OpenApiParameter(n, str) for n in ("status", "course", "from", "to")], responses=EarningSerializer(many=True))
    def get(self, request):
        return _page(request, _earnings(request), EarningSerializer)


class EarningExportView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: earnings"], summary="Export earnings (fmt=csv|xlsx|pdf)", parameters=[OpenApiParameter("fmt", str)], responses={200: bytes})
    def get(self, request):
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx", "pdf"):
            raise ServiceError("fmt must be csv, xlsx or pdf.", "validation_error", 400)
        rows = [[e.created_at.date().isoformat(), e.course.title, e.sale_amount, e.platform_percent, e.platform_fee, e.teacher_amount, e.reversed_amount, e.status]
                for e in _earnings(request)[:20000]]
        return export_response(fmt, ["Date", "Course", "Sale", "Platform %", "Platform fee", "Your share", "Refunded share", "Status"], rows, "earnings", "Earnings")


@throttled("payment", methods=("POST",))
class TeacherPayoutsView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: payouts"], summary="My payouts", responses=PayoutSerializer(many=True))
    def get(self, request):
        return _page(request, Payout.objects.filter(teacher=request.user).order_by("-requested_at", "-id"), PayoutSerializer)

    @extend_schema(tags=["Teacher: payouts"], summary="Request a payout of all available earnings (net of clawbacks; TDS applied; min amount enforced)", request=None, responses={201: PayoutDetailSerializer})
    def post(self, request):
        return Response(PayoutDetailSerializer(services.request_payout(request.user)).data, status=status.HTTP_201_CREATED)


class TeacherPayoutDetailView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: payouts"], summary="Payout statement (bank details masked)", responses=PayoutDetailSerializer)
    def get(self, request, pk):
        p = Payout.objects.filter(pk=pk, teacher=request.user).first()
        if not p:
            raise NotFound("Payout not found.")
        return Response(PayoutDetailSerializer(p).data)


class TeacherPayoutStatementExportView(APIView):
    permission_classes = TEACHER

    @extend_schema(tags=["Teacher: payouts"], summary="Statement export of one payout's earnings (fmt=csv|xlsx|pdf)", parameters=[OpenApiParameter("fmt", str)], responses={200: bytes})
    def get(self, request, pk):
        p = Payout.objects.filter(pk=pk, teacher=request.user).first()
        if not p:
            raise NotFound("Payout not found.")
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx", "pdf"):
            raise ServiceError("fmt must be csv, xlsx or pdf.", "validation_error", 400)
        rows = [[e.created_at.date().isoformat(), e.course.title, e.sale_amount, e.platform_fee, e.payable] for e in TeacherEarning.objects.filter(payout=p).select_related("course")]
        rows += [["", "Gross", "", "", p.gross_amount], ["", f"TDS @ {p.tds_rate}%", "", "", -p.tds_amount], ["", "Net payable", "", "", p.net_amount]]
        return export_response(fmt, ["Date", "Course", "Sale", "Platform fee", "Amount"], rows, f"payout-{p.pk}", f"Payout {p.pk}")


# ------------------------------------------------------------------ admin
class AdminPayoutsView(APIView):
    permission_classes = [IsAuthenticated, require("payout.view")]

    @extend_schema(tags=["Admin: payouts"], summary="Payout requests", parameters=[OpenApiParameter(n, str) for n in ("status", "teacher")], responses=AdminPayoutSerializer(many=True))
    def get(self, request):
        p = request.query_params
        qs = Payout.objects.select_related("teacher").order_by("-requested_at", "-id")
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("teacher", "").isdigit():
            qs = qs.filter(teacher_id=int(p["teacher"]))
        return _page(request, qs, AdminPayoutSerializer)


def _p(pk):
    p = Payout.objects.select_related("teacher").filter(pk=pk).first()
    if not p:
        raise NotFound("Payout not found.")
    return p


class AdminPayoutDetailView(APIView):
    permission_classes = [IsAuthenticated, require("payout.view")]

    @extend_schema(tags=["Admin: payouts"], summary="Payout with frozen statement (bank details masked)", responses=AdminPayoutSerializer)
    def get(self, request, pk):
        return Response(AdminPayoutSerializer(_p(pk)).data)


class _Action(APIView):
    perm = "payout.approve"

    def get_permissions(self):
        return [IsAuthenticated(), require(self.perm)()]

    def run(self, request, pk):
        raise NotImplementedError

    def post(self, request, pk):
        return Response(AdminPayoutSerializer(self.run(request, pk)).data)


class AdminPayoutApproveView(_Action):
    @extend_schema(tags=["Admin: payouts"], summary="Approve a requested payout", request=None, responses=AdminPayoutSerializer)
    def post(self, request, pk):
        return super().post(request, pk)

    def run(self, request, pk):
        return services.approve(request.user, pk)


class AdminPayoutRejectView(_Action):
    @extend_schema(tags=["Admin: payouts"], summary="Reject (reason required); earnings return to the teacher's available balance", request=Obj("Reason"), responses=AdminPayoutSerializer)
    def post(self, request, pk):
        return super().post(request, pk)

    def run(self, request, pk):
        return services.reject(request.user, pk, request.data.get("reason", ""))


class AdminPayoutPaidView(_Action):
    perm = "payout.pay"

    @extend_schema(tags=["Admin: payouts"], summary="Mark an approved payout paid with the bank/UTR reference (idempotent for the same reference)", request=Obj("PaidIn"), responses=AdminPayoutSerializer)
    def post(self, request, pk):
        return super().post(request, pk)

    def run(self, request, pk):
        return services.mark_paid(request.user, pk, request.data.get("reference", ""))


class AdminPayoutFailedView(_Action):
    perm = "payout.pay"

    @extend_schema(tags=["Admin: payouts"], summary="Mark an approved payout failed; earnings return to the teacher", request=Obj("Reason"), responses=AdminPayoutSerializer)
    def post(self, request, pk):
        return super().post(request, pk)

    def run(self, request, pk):
        return services.mark_failed(request.user, pk, request.data.get("reason", ""))


class AdminFinanceSummaryView(APIView):
    permission_classes = [IsAuthenticated, require("finance.view")]

    @extend_schema(tags=["Admin: payouts"], summary="Teacher liability, payout pipeline and ledger-consistency issues", responses=Obj("FinanceSummary"))
    def get(self, request):
        e = {r["status"]: r for r in TeacherEarning.objects.values("status").annotate(n=Count("id"), t=Sum("teacher_amount"), r=Sum("reversed_amount"))}
        liability = lambda k: str((e.get(k, {}).get("t") or 0) - (e.get(k, {}).get("r") or 0))
        pay = {r["status"]: {"count": r["n"], "net": str(r["t"] or 0), "tds": str(r["d"] or 0)} for r in Payout.objects.values("status").annotate(n=Count("id"), t=Sum("net_amount"), d=Sum("tds_amount"))}
        return Response({"earnings_pending": liability("pending"), "earnings_available": liability("available"), "earnings_locked": liability("locked"), "earnings_paid": liability("paid"),
                         "payouts": pay, "ledger_issues": services.ledger_check()})
