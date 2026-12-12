"""Support tickets: customer side and staff queue."""
from django.db.models import Count, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.common.exceptions import NotFound, ServiceError
from apps.common.pagination import StandardPagination
from apps.common.permissions import require
from apps.common.throttling import throttled
from apps.rbac.services import user_has_perm

from . import services
from .models import SupportTicket, TicketReply
from .serializers import TicketCreateSerializer, TicketListSerializer, TicketReplySerializer, passthrough

Obj = passthrough
PARSERS = [MultiPartParser, FormParser, JSONParser]


def _files(request):
    return request.FILES.getlist("files") if hasattr(request, "FILES") else []


def _detail(t, *, staff, request):
    replies = t.replies.all() if staff else t.replies.filter(is_internal=False)
    replies = replies.select_related("author").prefetch_related("attachments")
    return {**TicketListSerializer(t, context={"staff": staff}).data, "replies": TicketReplySerializer(replies, many=True, context={"request": request}).data}


def _page(request, qs, ser, ctx):
    pg = StandardPagination()
    page = pg.paginate_queryset(qs, request)
    return pg.get_paginated_response(ser(page, many=True, context=ctx).data)


# ------------------------------------------------------------------ customer
@throttled("contact", methods=("POST",))
class MyTicketsView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = PARSERS

    @extend_schema(tags=["Support"], summary="My tickets", parameters=[OpenApiParameter("status", str)], responses=TicketListSerializer(many=True))
    def get(self, request):
        qs = SupportTicket.objects.filter(user=request.user)
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"])
        return _page(request, qs, TicketListSerializer, {"staff": False})

    @extend_schema(tags=["Support"], summary="Open a ticket (optional course/order of mine; up to 5 attachments in `files`)", request=TicketCreateSerializer, responses=Obj("Ticket"))
    def post(self, request):
        from apps.catalog.models import Course
        from apps.commerce.models import Order

        ser = TicketCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        course = Course.objects.filter(pk=d["course"], deleted_at__isnull=True).first() if d.get("course") else None
        if d.get("course") and not course:
            raise NotFound("Course not found.")
        order = Order.objects.filter(pk=d["order"]).first() if d.get("order") else None
        if d.get("order") and not order:
            raise NotFound("Order not found.")
        t = services.open_ticket(request.user, subject=d["subject"], body=d["body"], category=d["category"], priority=d["priority"], course=course, order=order, files=_files(request))
        return Response(_detail(t, staff=False, request=request), status=status.HTTP_201_CREATED)


def _mine(request, pk):
    t = SupportTicket.objects.filter(pk=pk, user=request.user).first()
    if not t:
        raise NotFound("Ticket not found.")
    return t


@throttled("contact", methods=("POST",))
class MyTicketDetailView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = PARSERS

    @extend_schema(tags=["Support"], summary="Ticket thread (internal staff notes are never shown)", responses=Obj("TicketDetail"))
    def get(self, request, pk):
        return Response(_detail(_mine(request, pk), staff=False, request=request))

    @extend_schema(tags=["Support"], summary="Reply to my ticket (reopens a pending/resolved ticket)", request=Obj("TicketReplyIn"), responses=Obj("TicketDetail"))
    def post(self, request, pk):
        t = _mine(request, pk)
        services.add_reply(request.user, t, request.data.get("body", ""), staff=False, files=_files(request))
        t.refresh_from_db()
        return Response(_detail(t, staff=False, request=request), status=status.HTTP_201_CREATED)

    @extend_schema(tags=["Support"], summary="Close or reopen my ticket (reopen within 14 days)", request=Obj("TicketStatusIn"), responses=Obj("TicketDetail"))
    def patch(self, request, pk):
        t = services.set_ticket_status(request.user, _mine(request, pk), request.data.get("status", ""), staff=False)
        return Response(_detail(t, staff=False, request=request))


# ------------------------------------------------------------------ staff
class StaffTicketsView(APIView):
    permission_classes = [IsAuthenticated, require("ticket.view")]

    @extend_schema(tags=["Admin: support"], summary="Ticket queue", parameters=[OpenApiParameter(n, str) for n in ("status", "priority", "category", "assigned", "q")], responses=TicketListSerializer(many=True))
    def get(self, request):
        p = request.query_params
        qs = SupportTicket.objects.select_related("user", "assigned_to")
        for f in ("status", "priority", "category"):
            if p.get(f):
                qs = qs.filter(**{f: p[f]})
        if p.get("assigned") == "me":
            qs = qs.filter(assigned_to=request.user)
        elif p.get("assigned") == "none":
            qs = qs.filter(assigned_to__isnull=True)
        elif p.get("assigned", "").isdigit():
            qs = qs.filter(assigned_to_id=int(p["assigned"]))
        if p.get("q"):
            q = p["q"].strip()
            cond = Q(subject__icontains=q) | Q(user__email__icontains=q)
            if q.upper().startswith("T-") and q[2:].isdigit():
                cond |= Q(pk=int(q[2:]))
            qs = qs.filter(cond)
        return _page(request, qs, TicketListSerializer, {"staff": True})


def _any(pk):
    t = SupportTicket.objects.select_related("user", "assigned_to").filter(pk=pk).first()
    if not t:
        raise NotFound("Ticket not found.")
    return t


class StaffTicketDetailView(APIView):
    permission_classes = [IsAuthenticated, require("ticket.view")]
    parser_classes = PARSERS

    @extend_schema(tags=["Admin: support"], summary="Ticket thread incl. internal notes", responses=Obj("TicketDetail"))
    def get(self, request, pk):
        return Response(_detail(_any(pk), staff=True, request=request))

    @extend_schema(tags=["Admin: support"], summary="Reply to the customer or add an internal note (is_internal=true)", request=Obj("StaffReplyIn"), responses=Obj("TicketDetail"))
    def post(self, request, pk):
        if not user_has_perm(request.user, "ticket.manage"):
            raise NotFound("Ticket not found.")
        t = _any(pk)
        internal = str(request.data.get("is_internal", "")).lower() in ("1", "true")
        services.add_reply(request.user, t, request.data.get("body", ""), staff=True, internal=internal, files=_files(request))
        t.refresh_from_db()
        return Response(_detail(t, staff=True, request=request), status=status.HTTP_201_CREATED)

    @extend_schema(tags=["Admin: support"], summary="Change status / priority", request=Obj("StaffTicketPatch"), responses=Obj("TicketDetail"))
    def patch(self, request, pk):
        if not user_has_perm(request.user, "ticket.manage"):
            raise NotFound("Ticket not found.")
        t = _any(pk)
        if request.data.get("priority"):
            if request.data["priority"] not in ("low", "normal", "high"):
                raise ServiceError("Invalid priority.", "invalid_priority", 400)
            t.priority = request.data["priority"]
            t.save(update_fields=["priority", "updated_at"])
        if request.data.get("status"):
            t = services.set_ticket_status(request.user, t, request.data["status"], staff=True)
        return Response(_detail(t, staff=True, request=request))


class StaffTicketAssignView(APIView):
    permission_classes = [IsAuthenticated, require("ticket.assign")]

    @extend_schema(tags=["Admin: support"], summary="Assign (assignee id) or unassign (null)", request=Obj("Assign"), responses=Obj("TicketDetail"))
    def post(self, request, pk):
        t = _any(pk)
        aid = request.data.get("assignee")
        assignee = None
        if aid not in (None, ""):
            assignee = User.objects.filter(pk=aid).first() if str(aid).isdigit() else None
            if not assignee:
                raise ServiceError("Assignee not found.", "invalid_assignee", 400)
        t = services.assign_ticket(request.user, t, assignee)
        return Response(_detail(t, staff=True, request=request))


class StaffTicketStatsView(APIView):
    permission_classes = [IsAuthenticated, require("ticket.view")]

    @extend_schema(tags=["Admin: support"], summary="Queue counts by status/priority", responses=Obj("TicketStats"))
    def get(self, request):
        by = dict(SupportTicket.objects.values_list("status").annotate(n=Count("id")))
        pri = dict(SupportTicket.objects.exclude(status="closed").values_list("priority").annotate(n=Count("id")))
        return Response({"by_status": by, "open_by_priority": pri, "unassigned": SupportTicket.objects.filter(assigned_to__isnull=True).exclude(status__in=("closed", "resolved")).count()})
