"""Notification centre, preferences, devices, announcements, direct messages, gamification."""
from django.db.models import Count, F, Max, Q, Sum
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.catalog.models import Course
from apps.catalog.views_teacher import own_course_or_404
from apps.common.audit import log_action
from apps.common.exceptions import Forbidden, NotFound, ServiceError
from apps.common.permissions import IsApprovedTeacher, IsStudent
from apps.common.throttling import throttled

from . import services
from .models import Announcement, Badge, DeviceToken, Message, Notification, PointsLedger, StreakState, UserBadge
from .notifications import ALWAYS_EMAIL, DEFAULTS
from .serializers import (AnnouncementSerializer, BadgeSerializer, CourseAnnouncementSerializer, DeviceSerializer, MessageSerializer, NotificationSerializer,
                          PreferencesSerializer, SendMessageSerializer, passthrough)

Obj = passthrough
AUTH = [IsAuthenticated]


# ------------------------------------------------------------------ notification centre
class NotificationListView(generics.ListAPIView):
    permission_classes = AUTH
    serializer_class = NotificationSerializer

    @extend_schema(tags=["Notifications"], summary="My notifications", parameters=[OpenApiParameter("category", str), OpenApiParameter("unread", bool)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        qs = Notification.objects.filter(user=self.request.user)
        p = self.request.query_params
        if p.get("category"):
            qs = qs.filter(category=p["category"])
        if p.get("unread", "").lower() in ("1", "true"):
            qs = qs.filter(read_at__isnull=True)
        return qs


class UnreadCountView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Notifications"], summary="Unread count (total and per category)", responses=Obj("UnreadCount"))
    def get(self, request):
        rows = Notification.objects.filter(user=request.user, read_at__isnull=True).values("category").annotate(n=Count("id"))
        by = {r["category"]: r["n"] for r in rows}
        return Response({"unread": sum(by.values()), "by_category": by})


class NotificationReadView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Notifications"], summary="Mark one notification read (idempotent)", request=None, responses=NotificationSerializer)
    def post(self, request, pk):
        n = Notification.objects.filter(pk=pk, user=request.user).first()
        if not n:
            raise NotFound("Notification not found.")
        if n.read_at is None:
            n.read_at = timezone.now()
            n.save(update_fields=["read_at"])
        return Response(NotificationSerializer(n).data)

    @extend_schema(tags=["Notifications"], summary="Delete a notification", responses={204: None})
    def delete(self, request, pk):
        deleted, _ = Notification.objects.filter(pk=pk, user=request.user).delete()
        if not deleted:
            raise NotFound("Notification not found.")
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationReadAllView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Notifications"], summary="Mark all read", request=None, responses=Obj("Updated"))
    def post(self, request):
        n = Notification.objects.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
        return Response({"updated": n})


class PreferencesView(APIView):
    permission_classes = AUTH

    def _payload(self, user):
        saved = user.profile.notification_preferences or {}
        cats = sorted({d[0] for d in DEFAULTS.values()})
        return {"preferences": {c: {ch: saved.get(c, {}).get(ch, ch == "email") for ch in ("email", "sms", "whatsapp", "push")} for c in cats},
                "locked_email_categories": sorted(ALWAYS_EMAIL)}

    @extend_schema(tags=["Notifications"], summary="Notification preferences per category/channel (sms/whatsapp/push are opt-in)", responses=Obj("Preferences"))
    def get(self, request):
        return Response(self._payload(request.user))

    @extend_schema(tags=["Notifications"], summary="Update preferences. Email for transactional categories cannot be switched off.", request=PreferencesSerializer, responses=Obj("Preferences"))
    def put(self, request):
        data = PreferencesSerializer().to_internal_value(request.data)
        p = request.user.profile
        merged = {**(p.notification_preferences or {})}
        for cat, chans in data.items():
            merged[cat] = {**merged.get(cat, {}), **chans}
            if cat in ALWAYS_EMAIL:
                merged[cat]["email"] = True
        p.notification_preferences = merged
        p.save(update_fields=["notification_preferences", "updated_at"])
        return Response(self._payload(request.user))


class DeviceListView(generics.ListCreateAPIView):
    permission_classes = AUTH
    serializer_class = DeviceSerializer
    pagination_class = None

    def get_queryset(self):
        return DeviceToken.objects.filter(user=self.request.user).order_by("-created_at")

    @extend_schema(tags=["Notifications"], summary="Register a push device (a token moves to the latest account that registers it)")
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d, created = DeviceToken.objects.update_or_create(token=ser.validated_data["token"], defaults={"user": request.user, "platform": ser.validated_data["platform"]})
        return Response(DeviceSerializer(d).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class DeviceDeleteView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Notifications"], summary="Unregister a device", responses={204: None})
    def delete(self, request, pk):
        deleted, _ = DeviceToken.objects.filter(pk=pk, user=request.user).delete()
        if not deleted:
            raise NotFound("Device not found.")
        return Response(status=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ announcements
class PlatformAnnouncementsView(generics.ListAPIView):
    """Platform-wide announcements addressed to the caller's role."""

    permission_classes = AUTH
    serializer_class = AnnouncementSerializer

    @extend_schema(tags=["Announcements"], summary="Platform announcements for me")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        role = {"student": "students", "teacher": "teachers"}.get(self.request.user.role)
        aud = ["all"] + ([role] if role else [])
        return (Announcement.objects.filter(course__isnull=True, audience__in=aud).filter(Q(publish_at__isnull=True) | Q(publish_at__lte=timezone.now()))
                .select_related("author"))


@throttled("bulk_notify", methods=("POST",))
class TeacherAnnouncementsView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, IsApprovedTeacher]
    serializer_class = CourseAnnouncementSerializer

    def _course(self, content):
        return own_course_or_404(self.request.user, self.kwargs["course_id"], content=content)

    @extend_schema(tags=["Teacher: announcements"], summary="Announcements of my course")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        return Announcement.objects.filter(course=self._course(False)).select_related("author")

    @extend_schema(tags=["Teacher: announcements"], summary="Post a course announcement (notifies enrolled learners once; publish_at schedules it)")
    def post(self, request, course_id):
        course = self._course(True)
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        publish_at = ser.validated_data.get("publish_at")
        ann = Announcement.objects.create(course=course, author=request.user, audience="students", **{k: v for k, v in ser.validated_data.items() if k != "audience"})
        services.publish_announcement(request.user, ann)
        return Response(self.get_serializer(ann).data, status=status.HTTP_201_CREATED)


class TeacherAnnouncementDetailView(APIView):
    permission_classes = [IsAuthenticated, IsApprovedTeacher]

    def _get(self, request, pk):
        a = Announcement.objects.filter(pk=pk, course__isnull=False).select_related("course", "author").first()
        if not a:
            raise NotFound("Announcement not found.")
        own_course_or_404(request.user, a.course_id, content=True)
        return a

    @extend_schema(tags=["Teacher: announcements"], summary="Edit an announcement (title/body/pin; learners already notified are not re-notified)", request=CourseAnnouncementSerializer, responses=CourseAnnouncementSerializer)
    def patch(self, request, pk):
        a = self._get(request, pk)
        ser = CourseAnnouncementSerializer(a, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        if a.notified_at and "publish_at" in ser.validated_data:
            raise ServiceError("A sent announcement cannot be rescheduled.", "already_sent", 409)
        ser.save()
        log_action(request.user, "announcement.update", a)
        return Response(ser.data)

    @extend_schema(tags=["Teacher: announcements"], summary="Delete an announcement", responses={204: None})
    def delete(self, request, pk):
        a = self._get(request, pk)
        log_action(request.user, "announcement.delete", a)
        a.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ direct messages
class ConversationsView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Messages"], summary="My conversations (one per counterpart per course) with last message and unread count", responses=Obj("Conversation")(many=True))
    def get(self, request):
        me = request.user
        rows = (Message.objects.filter(Q(sender=me) | Q(recipient=me)).annotate(peer=F("recipient_id") + F("sender_id") - me.pk)
                .values("peer", "course_id").annotate(last_id=Max("id"), unread=Count("id", filter=Q(recipient=me, read_at__isnull=True))).order_by("-last_id")[:200])
        last = {m.pk: m for m in Message.objects.filter(pk__in=[r["last_id"] for r in rows]).select_related("sender", "recipient", "course")}
        out = []
        for r in rows:
            m = last[r["last_id"]]
            other = m.recipient if m.sender_id == me.pk else m.sender
            out.append({"user": {"id": other.pk, "name": other.name}, "course": {"id": m.course_id, "title": m.course.title} if m.course_id else None,
                        "last_message": {"id": m.pk, "body": m.body[:200], "created_at": m.created_at, "mine": m.sender_id == me.pk}, "unread": r["unread"]})
        return Response(out)


class ThreadView(generics.ListAPIView):
    permission_classes = AUTH
    serializer_class = MessageSerializer

    @extend_schema(tags=["Messages"], summary="Thread with one person about one course (marks received messages read)", parameters=[OpenApiParameter("course", int, required=True)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        me, other = self.request.user, self.kwargs["user_id"]
        course = self.request.query_params.get("course", "")
        if not course.isdigit():
            raise ServiceError("course is required.", "course_required", 400)
        return Message.objects.filter(course_id=int(course)).filter(Q(sender=me, recipient_id=other) | Q(sender_id=other, recipient=me))

    def list(self, request, *a, **kw):
        resp = super().list(request, *a, **kw)
        Message.objects.filter(course_id=int(request.query_params["course"]), sender_id=self.kwargs["user_id"], recipient=request.user, read_at__isnull=True).update(read_at=timezone.now())
        return resp


@throttled("messaging")
class SendMessageView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Messages"], summary="Send a message (learner <-> course teaching staff only)", request=SendMessageSerializer, responses={201: MessageSerializer})
    def post(self, request):
        ser = SendMessageSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        recipient = User.objects.filter(pk=d["recipient"]).first()
        course = Course.objects.filter(pk=d["course"], deleted_at__isnull=True).select_related("teacher").first()
        if not recipient or not course:
            raise NotFound("Recipient or course not found.")
        m = services.send_message(request.user, recipient, course, d["body"])
        from .notifications import notify

        notify(recipient, "announcement", {"title": f"New message from {request.user.name}", "body": m.body[:200]}, dedupe_key=f"message:{m.pk}", channels=["in_app"],
               data={"message_id": m.pk, "course_id": course.pk, "from": request.user.pk})
        return Response(MessageSerializer(m, context={"request": request}).data, status=status.HTTP_201_CREATED)


# ------------------------------------------------------------------ gamification
class BadgesView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Gamification"], summary="All badges with my earned status", responses=Obj("BadgeStatus")(many=True))
    def get(self, request):
        earned = dict(UserBadge.objects.filter(user=request.user).values_list("badge_id", "awarded_at"))
        return Response([{**BadgeSerializer(b).data, "earned": b.pk in earned, "awarded_at": earned.get(b.pk)} for b in Badge.objects.filter(is_active=True).order_by("points", "id")])


class PointsView(APIView):
    permission_classes = AUTH

    @extend_schema(tags=["Gamification"], summary="My points total, streak and recent history", responses=Obj("Points"))
    def get(self, request):
        s = StreakState.objects.filter(user=request.user).first()
        today = timezone.localdate()
        cur = s.current if s and s.last_active_date and s.last_active_date >= today - timezone.timedelta(days=1) else 0
        return Response({"total": PointsLedger.objects.filter(user=request.user).aggregate(t=Sum("points"))["t"] or 0, "streak": {"current": cur, "longest": s.longest if s else 0},
                         "history": list(PointsLedger.objects.filter(user=request.user).order_by("-created_at", "-id").values("points", "reason", "created_at")[:50])})


class LeaderboardView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    @extend_schema(tags=["Gamification"], summary="Top learners by points. Privacy: first name and last initial only, never email.",
                   parameters=[OpenApiParameter("period", str, enum=["week", "all"])], responses=Obj("Leaderboard"))
    def get(self, request):
        period = request.query_params.get("period", "all")
        if period not in ("week", "all"):
            raise ServiceError("period must be week or all.", "invalid_filter", 400)
        qs = PointsLedger.objects.filter(user__status="active", user__role="student")
        if period == "week":
            qs = qs.filter(created_at__gte=timezone.now() - timezone.timedelta(days=7))
        totals = list(qs.values("user_id").annotate(points=Sum("points")).filter(points__gt=0).order_by("-points", "user_id")[:20])
        users = {u.pk: u for u in User.objects.filter(pk__in=[t["user_id"] for t in totals])}

        def label(u):
            parts = u.name.split()
            return f"{parts[0]} {parts[-1][0]}." if len(parts) > 1 else parts[0] if parts else "Learner"

        mine = qs.filter(user=request.user).aggregate(p=Sum("points"))["p"] or 0
        rank = (qs.values("user_id").annotate(points=Sum("points")).filter(points__gt=mine).count() + 1) if mine > 0 else None
        return Response({"period": period, "top": [{"rank": i + 1, "name": label(users[t["user_id"]]), "points": t["points"], "me": t["user_id"] == request.user.pk} for i, t in enumerate(totals)],
                         "me": {"points": mine, "rank": rank}})
