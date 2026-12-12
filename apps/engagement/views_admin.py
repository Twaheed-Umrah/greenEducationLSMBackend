"""Admin communication tools: platform announcements, broadcasts, notification templates, badges, content reports."""
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.common.permissions import require

from . import services
from .models import Announcement, Badge, Broadcast, NotificationTemplate
from .notifications import DEFAULTS
from .serializers import AnnouncementSerializer, BadgeSerializer, BroadcastSerializer, TemplateSerializer, passthrough

Obj = passthrough


def P(code):
    return [IsAuthenticated, require(code)]


# ------------------------------------------------------------------ platform announcements
class AdminAnnouncementsView(generics.ListCreateAPIView):
    serializer_class = AnnouncementSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("announcement.view" if self.request.method == "GET" else "announcement.create")()]

    def get_queryset(self):
        return Announcement.objects.filter(course__isnull=True).select_related("author")

    @extend_schema(tags=["Admin: announcements"], summary="Platform announcements")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: announcements"], summary="Create (and publish, or schedule with publish_at) a platform announcement")
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ann = ser.save(author=request.user, course=None)
        services.publish_announcement(request.user, ann)
        return Response(self.get_serializer(ann).data, status=status.HTTP_201_CREATED)


class AdminAnnouncementDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("announcement.view" if self.request.method == "GET" else "announcement.create")()]

    def _get(self, pk):
        a = Announcement.objects.filter(pk=pk, course__isnull=True).first()
        if not a:
            raise NotFound("Announcement not found.")
        return a

    @extend_schema(tags=["Admin: announcements"], responses=AnnouncementSerializer)
    def get(self, request, pk):
        return Response(AnnouncementSerializer(self._get(pk)).data)

    @extend_schema(tags=["Admin: announcements"], request=AnnouncementSerializer, responses=AnnouncementSerializer)
    def patch(self, request, pk):
        a = self._get(pk)
        ser = AnnouncementSerializer(a, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        if a.notified_at and "publish_at" in ser.validated_data:
            raise Conflict("A sent announcement cannot be rescheduled.", "already_sent")
        ser.save()
        log_action(request.user, "announcement.update", a)
        return Response(ser.data)

    @extend_schema(tags=["Admin: announcements"], responses={204: None})
    def delete(self, request, pk):
        a = self._get(pk)
        log_action(request.user, "announcement.delete", a)
        a.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ broadcasts
class BroadcastListView(generics.ListCreateAPIView):
    serializer_class = BroadcastSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("broadcast.send")()]

    def get_queryset(self):
        return Broadcast.objects.all()

    @extend_schema(tags=["Admin: broadcasts"], summary="Broadcasts")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: broadcasts"], summary="Create a draft (scheduled_at makes it scheduled). Audience: {role: student|teacher|all, course: id}")
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        b = ser.save(created_by=request.user, status="scheduled" if ser.validated_data.get("scheduled_at") else "draft")
        log_action(request.user, "broadcast.create", b)
        return Response(self.get_serializer(b).data, status=status.HTTP_201_CREATED)


class BroadcastDetailView(APIView):
    permission_classes = P("broadcast.send")

    def _get(self, pk):
        b = Broadcast.objects.filter(pk=pk).first()
        if not b:
            raise NotFound("Broadcast not found.")
        return b

    @extend_schema(tags=["Admin: broadcasts"], responses=BroadcastSerializer)
    def get(self, request, pk):
        return Response(BroadcastSerializer(self._get(pk)).data)

    @extend_schema(tags=["Admin: broadcasts"], request=BroadcastSerializer, responses=BroadcastSerializer)
    def patch(self, request, pk):
        b = self._get(pk)
        if b.status not in ("draft", "scheduled"):
            raise Conflict("Only draft or scheduled broadcasts can be edited.", "broadcast_locked")
        ser = BroadcastSerializer(b, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        if b.status != "sent":
            b.status = "scheduled" if b.scheduled_at else "draft"
            b.save(update_fields=["status", "updated_at"])
        return Response(BroadcastSerializer(b).data)

    @extend_schema(tags=["Admin: broadcasts"], responses={204: None})
    def delete(self, request, pk):
        b = self._get(pk)
        if b.status in ("sending", "sent"):
            raise Conflict("A broadcast that was sent cannot be deleted.", "broadcast_locked")
        log_action(request.user, "broadcast.delete", b)
        b.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class BroadcastSendView(APIView):
    permission_classes = P("broadcast.send")

    @extend_schema(tags=["Admin: broadcasts"], summary="Send now (idempotent: a sent broadcast is never re-sent)", request=None, responses=BroadcastSerializer)
    def post(self, request, pk):
        b = Broadcast.objects.filter(pk=pk).first()
        if not b:
            raise NotFound("Broadcast not found.")
        if b.status in ("sending", "sent"):
            raise Conflict("This broadcast was already sent.", "already_sent")
        from .tasks import send_broadcast

        log_action(request.user, "broadcast.send", b, audience=b.audience, channels=b.channels)
        transaction.on_commit(lambda: send_broadcast.delay(b.pk))
        b.refresh_from_db()
        return Response(BroadcastSerializer(b).data, status=status.HTTP_202_ACCEPTED)


class BroadcastPreviewView(APIView):
    permission_classes = P("broadcast.send")

    @extend_schema(tags=["Admin: broadcasts"], summary="Audience size for an audience spec", request=Obj("AudienceIn"), responses=Obj("AudienceSize"))
    def post(self, request):
        aud = request.data.get("audience") or {}
        if not isinstance(aud, dict) or set(aud) - {"role", "course"}:
            raise ServiceError("Audience may contain only 'role' and 'course'.", "invalid_audience", 400)
        return Response({"recipients": services.audience_queryset(aud).count()})


# ------------------------------------------------------------------ notification templates
class TemplateListView(generics.ListCreateAPIView):
    serializer_class = TemplateSerializer
    pagination_class = None

    def get_permissions(self):
        return [IsAuthenticated(), require("notification.update")()]

    def get_queryset(self):
        return NotificationTemplate.objects.all().order_by("key", "channel", "language")

    @extend_schema(tags=["Admin: notification templates"], summary="Overrides stored in the DB")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: notification templates"], summary="Create an override (only simple {placeholders} of the notification are allowed)")
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        t = ser.save()
        log_action(request.user, "notification_template.create", t)
        return Response(self.get_serializer(t).data, status=status.HTTP_201_CREATED)


class TemplateDetailView(APIView):
    permission_classes = P("notification.update")

    @extend_schema(tags=["Admin: notification templates"], request=TemplateSerializer, responses=TemplateSerializer)
    def patch(self, request, pk):
        t = NotificationTemplate.objects.filter(pk=pk).first()
        if not t:
            raise NotFound("Template not found.")
        ser = TemplateSerializer(t, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        log_action(request.user, "notification_template.update", t)
        return Response(ser.data)

    @extend_schema(tags=["Admin: notification templates"], summary="Delete override (falls back to the built-in default)", responses={204: None})
    def delete(self, request, pk):
        t = NotificationTemplate.objects.filter(pk=pk).first()
        if not t:
            raise NotFound("Template not found.")
        log_action(request.user, "notification_template.delete", t)
        t.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class TemplateDefaultsView(APIView):
    permission_classes = P("notification.update")

    @extend_schema(tags=["Admin: notification templates"], summary="Built-in notification keys with default text and allowed placeholders", responses=Obj("TemplateDefaults"))
    def get(self, request):
        return Response({k: {"category": v[0], "title": v[1], "body": v[2], "channels": v[3], "placeholders": sorted(services.placeholders_for(k))} for k, v in DEFAULTS.items()})


# ------------------------------------------------------------------ badges
class AdminBadgesView(generics.ListCreateAPIView):
    serializer_class = BadgeSerializer
    pagination_class = None

    def get_permissions(self):
        return [IsAuthenticated(), require("badge.view" if self.request.method == "GET" else "badge.create")()]

    def get_queryset(self):
        return Badge.objects.all().order_by("code")

    @extend_schema(tags=["Admin: badges"])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: badges"])
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        b = ser.save()
        log_action(request.user, "badge.create", b)
        return Response(self.get_serializer(b).data, status=status.HTTP_201_CREATED)


class AdminBadgeDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("badge.update")()]

    @extend_schema(tags=["Admin: badges"], request=BadgeSerializer, responses=BadgeSerializer)
    def patch(self, request, pk):
        b = Badge.objects.filter(pk=pk).first()
        if not b:
            raise NotFound("Badge not found.")
        ser = BadgeSerializer(b, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        log_action(request.user, "badge.update", b)
        return Response(ser.data)
