"""Learner tools API: notes (+export), bookmarks, highlights, study goal, discussions / lesson Q&A with moderation."""
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import Forbidden, NotFound, ServiceError
from apps.common.exports import safe_cell, to_csv
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsStudent
from apps.common.throttling import throttled
from apps.enrollments.serializers import passthrough

from . import learner_services as svc
from .learner_serializers import (BookmarkEditSerializer, BookmarkWriteSerializer, DiscussionEditSerializer, DiscussionWriteSerializer, GoalSerializer, HighlightEditSerializer,
                                  HighlightWriteSerializer, NoteEditSerializer, NoteWriteSerializer, ReplyWriteSerializer, ReportWriteSerializer, ResolveReportSerializer,
                                  bookmark_dict, discussion_dict, highlight_dict, note_dict, reply_dict)
from .models import Bookmark, ContentReport, Discussion, Highlight, LearnerGoal, Note, Reply, Upvote

STUDENT = [IsAuthenticated, IsStudent]
ANY = [IsAuthenticated]
_LESSON_PARAMS = [OpenApiParameter("lesson", int), OpenApiParameter("course", int)]


class WriteThrottleMixin:
    """The scope applies to writes only; reading the board is not rate-limited by the write scope."""

    def get_throttles(self):
        return super().get_throttles() if self.request.method not in ("GET", "HEAD", "OPTIONS") else []


def _own(qs, user):
    return qs.filter(user=user)


def _filters(request, qs):
    p = request.query_params
    try:
        if p.get("lesson"):
            qs = qs.filter(lesson_id=int(p["lesson"]))
        if p.get("course"):
            qs = qs.filter(lesson__section__course_id=int(p["course"]))
    except ValueError:
        raise ServiceError("lesson and course must be numbers.", "validation_error", 400)
    return qs


def _fmt_ts(sec):
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


# ================================================================== notes
@extend_schema(tags=["learner-tools"], parameters=_LESSON_PARAMS, responses=passthrough("Note")(many=True))
class NoteListView(APIView):
    permission_classes = STUDENT

    def get(self, request):
        qs = _filters(request, _own(Note.objects.select_related("lesson__section"), request.user)).order_by("lesson_id", "position_seconds", "id")
        pager = StandardPagination()
        return pager.get_paginated_response([note_dict(n) for n in pager.paginate_queryset(qs, request, view=self)])

    @extend_schema(request=NoteWriteSerializer, responses={201: passthrough("Note")})
    def post(self, request):
        ser = NoteWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        lesson = svc.open_lesson_for(request.user, d["lesson"])
        svc.check_lesson_position(lesson, d["position_seconds"])
        svc.enforce_cap(Note.objects.filter(user=request.user, lesson=lesson), svc.MAX_NOTES_PER_LESSON, "notes")
        n = Note.objects.create(user=request.user, lesson=lesson, content=d["content"], position_seconds=d["position_seconds"])
        return Response(note_dict(Note.objects.select_related("lesson__section").get(pk=n.pk)), status=status.HTTP_201_CREATED)


@extend_schema(tags=["learner-tools"], responses=passthrough("Note"))
class NoteDetailView(APIView):
    permission_classes = STUDENT

    def _get(self, request, pk):
        return get_object_or_404(_own(Note.objects.select_related("lesson__section"), request.user), pk=pk)

    def get(self, request, pk):
        return Response(note_dict(self._get(request, pk)))

    @extend_schema(request=NoteEditSerializer)
    def patch(self, request, pk):
        n = self._get(request, pk)
        ser = NoteEditSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        lesson = svc.open_lesson_for(request.user, n.lesson_id)
        if "position_seconds" in ser.validated_data:
            svc.check_lesson_position(lesson, ser.validated_data["position_seconds"])
        for k, v in ser.validated_data.items():
            setattr(n, k, v)
        n.save()
        return Response(note_dict(n))

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        self._get(request, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["learner-tools"], parameters=[OpenApiParameter("course", int, required=True), OpenApiParameter("lesson", int),
                                                   OpenApiParameter("fmt", str, enum=["md", "txt", "csv"])], responses={200: bytes})
class NoteExportView(APIView):
    """Download the learner's own notes for a course, ordered by curriculum position, with timestamps."""
    permission_classes = STUDENT

    def get(self, request):
        if not request.query_params.get("course", "").isdigit():
            raise ServiceError("course is required.", "validation_error", 400, {"course": ["This query parameter is required."]})
        fmt = request.query_params.get("fmt", "md")
        if fmt not in ("md", "txt", "csv"):
            raise ServiceError("fmt must be md, txt or csv.", "validation_error", 400)
        notes = list(_filters(request, _own(Note.objects.select_related("lesson__section__course"), request.user))
                     .order_by("lesson__section__position", "lesson__section_id", "lesson__position", "lesson_id", "position_seconds", "id"))
        title = notes[0].lesson.section.course.title if notes else "Notes"
        if fmt == "csv":
            body = to_csv(["Section", "Lesson", "Timestamp", "Note", "Created"], [[n.lesson.section.title, n.lesson.title, _fmt_ts(n.position_seconds), n.content, n.created_at.isoformat()] for n in notes])
            ctype = "text/csv; charset=utf-8"
        else:
            lines, cur = [f"# {title}" if fmt == "md" else title, ""], None
            for n in notes:
                if n.lesson_id != cur:
                    cur = n.lesson_id
                    lines += [f"## {n.lesson.section.title} / {n.lesson.title}" if fmt == "md" else f"{n.lesson.section.title} / {n.lesson.title}", ""]
                lines += [f"- [{_fmt_ts(n.position_seconds)}] {n.content}" if fmt == "md" else f"[{_fmt_ts(n.position_seconds)}] {n.content}", ""]
            body, ctype = "\n".join(lines).encode("utf-8"), "text/markdown; charset=utf-8" if fmt == "md" else "text/plain; charset=utf-8"
        r = HttpResponse(body, content_type=ctype)
        r["Content-Disposition"] = f'attachment; filename="notes-course-{request.query_params["course"]}.{fmt}"'
        r["Cache-Control"] = "private, no-store"
        return r


# ================================================================== bookmarks
@extend_schema(tags=["learner-tools"], parameters=_LESSON_PARAMS, responses=passthrough("Bookmark")(many=True))
class BookmarkListView(APIView):
    permission_classes = STUDENT

    def get(self, request):
        qs = _filters(request, _own(Bookmark.objects.select_related("lesson__section"), request.user))
        pager = StandardPagination()
        return pager.get_paginated_response([bookmark_dict(b) for b in pager.paginate_queryset(qs, request, view=self)])

    @extend_schema(request=BookmarkWriteSerializer, responses={201: passthrough("Bookmark"), 200: passthrough("Bookmark")})
    def post(self, request):
        """Idempotent per lesson + position: bookmarking the same spot again returns the existing bookmark (200)."""
        ser = BookmarkWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        lesson = svc.open_lesson_for(request.user, d["lesson"])
        svc.check_lesson_position(lesson, d["position_seconds"])
        existing = Bookmark.objects.filter(user=request.user, lesson=lesson, position_seconds=d["position_seconds"]).first()
        if existing:
            return Response(bookmark_dict(existing))
        svc.enforce_cap(Bookmark.objects.filter(user=request.user, lesson=lesson), svc.MAX_BOOKMARKS_PER_LESSON, "bookmarks")
        b, created = Bookmark.objects.get_or_create(user=request.user, lesson=lesson, position_seconds=d["position_seconds"], defaults={"label": d["label"]})
        return Response(bookmark_dict(Bookmark.objects.select_related("lesson__section").get(pk=b.pk)), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@extend_schema(tags=["learner-tools"], responses=passthrough("Bookmark"))
class BookmarkDetailView(APIView):
    permission_classes = STUDENT

    def _get(self, request, pk):
        return get_object_or_404(_own(Bookmark.objects.select_related("lesson__section"), request.user), pk=pk)

    @extend_schema(request=BookmarkEditSerializer)
    def patch(self, request, pk):
        b = self._get(request, pk)
        ser = BookmarkEditSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        b.label = ser.validated_data["label"]
        b.save(update_fields=["label", "updated_at"])
        return Response(bookmark_dict(b))

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        self._get(request, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ================================================================== highlights
@extend_schema(tags=["learner-tools"], parameters=_LESSON_PARAMS, responses=passthrough("Highlight")(many=True))
class HighlightListView(APIView):
    permission_classes = STUDENT

    def get(self, request):
        qs = _filters(request, _own(Highlight.objects.select_related("lesson__section"), request.user))
        pager = StandardPagination()
        return pager.get_paginated_response([highlight_dict(h) for h in pager.paginate_queryset(qs, request, view=self)])

    @extend_schema(request=HighlightWriteSerializer, responses={201: passthrough("Highlight")})
    def post(self, request):
        ser = HighlightWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        lesson = svc.open_lesson_for(request.user, d["lesson"])
        if lesson.type not in ("text", "document", "slides", "pdf", "link", "code"):
            raise ServiceError("Highlights are available on text and document lessons.", "unsupported_lesson", 409)
        svc.enforce_cap(Highlight.objects.filter(user=request.user, lesson=lesson), svc.MAX_HIGHLIGHTS_PER_LESSON, "highlights")
        h = Highlight.objects.create(user=request.user, lesson=lesson, text=d["text"], note=d["note"], color=d["color"], anchor=d["anchor"])
        return Response(highlight_dict(Highlight.objects.select_related("lesson__section").get(pk=h.pk)), status=status.HTTP_201_CREATED)


@extend_schema(tags=["learner-tools"], responses=passthrough("Highlight"))
class HighlightDetailView(APIView):
    permission_classes = STUDENT

    def _get(self, request, pk):
        return get_object_or_404(_own(Highlight.objects.select_related("lesson__section"), request.user), pk=pk)

    @extend_schema(request=HighlightEditSerializer)
    def patch(self, request, pk):
        h = self._get(request, pk)
        ser = HighlightEditSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        for k, v in ser.validated_data.items():
            setattr(h, k, v)
        h.save()
        return Response(highlight_dict(h))

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        self._get(request, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ================================================================== study goal
@extend_schema(tags=["learner-tools"], responses=GoalSerializer)
class GoalView(APIView):
    permission_classes = STUDENT

    def get(self, request):
        g = LearnerGoal.objects.filter(user=request.user).first()
        return Response(GoalSerializer(g).data if g else {"daily_minutes": 30, "reminders_enabled": False, "reminder_time": None})

    @extend_schema(request=GoalSerializer)
    def put(self, request):
        g = LearnerGoal.objects.filter(user=request.user).first()
        ser = GoalSerializer(g, data=request.data, partial=g is not None)
        ser.is_valid(raise_exception=True)
        ser.save(user=request.user)
        return Response(ser.data)


# ================================================================== discussions
def _discussions(request, access, course):
    qs = Discussion.objects.filter(course=course).select_related("user", "lesson", "course")
    if not access.can_moderate:
        qs = qs.filter(is_hidden=False)
    p = request.query_params
    try:
        if p.get("lesson"):
            qs = qs.filter(lesson_id=int(p["lesson"]))
    except ValueError:
        raise ServiceError("lesson must be a number.", "validation_error", 400)
    if p.get("resolved") in ("true", "false"):
        qs = qs.filter(is_resolved=p["resolved"] == "true")
    if p.get("mine") == "true":
        qs = qs.filter(user=request.user)
    if p.get("hidden") == "true" and access.can_moderate:
        qs = qs.filter(is_hidden=True)
    q = (p.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(body__icontains=q))
    qs = qs.annotate(voted=Exists(Upvote.objects.filter(user=request.user, discussion=OuterRef("pk"))))
    sort = p.get("sort")
    if sort == "top":
        return qs.order_by("-is_pinned", "-upvote_count", "-created_at", "-pk")
    if sort == "unanswered":
        return qs.filter(is_resolved=False, reply_count=0).order_by("-is_pinned", "-created_at", "-pk")
    return qs.order_by("-is_pinned", "-created_at", "-pk")


@extend_schema(tags=["discussions"], parameters=[OpenApiParameter("lesson", int), OpenApiParameter("resolved", bool), OpenApiParameter("mine", bool), OpenApiParameter("q", str),
                                                 OpenApiParameter("sort", str, enum=["recent", "top", "unanswered"]), OpenApiParameter("hidden", bool, description="moderators only")],
               responses=passthrough("Discussion")(many=True))
@throttled("messaging")
class CourseDiscussionsView(WriteThrottleMixin, APIView):
    """Course board and lesson Q&A (pass ?lesson=). Learners, course staff and content moderators only."""
    permission_classes = ANY

    def get(self, request, course_id):
        access = svc.discussion_access(request.user, course_id)
        pager = StandardPagination()
        page = pager.paginate_queryset(_discussions(request, access, access.course), request, view=self)
        return pager.get_paginated_response([discussion_dict(d, access, request.user) for d in page])

    @extend_schema(request=DiscussionWriteSerializer, responses={201: passthrough("Discussion")})
    def post(self, request, course_id):
        access = svc.discussion_access(request.user, course_id)
        ser = DiscussionWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = svc.create_discussion(request.user, access, ser.validated_data["title"], ser.validated_data["body"], ser.validated_data.get("lesson"))
        d = _discussions(request, access, access.course).get(pk=d.pk)
        return Response(discussion_dict(d, access, request.user), status=status.HTTP_201_CREATED)


def _replies(request, access, d):
    qs = Reply.objects.filter(discussion=d).select_related("user")
    if not access.can_moderate:
        qs = qs.filter(is_hidden=False)
    return qs.annotate(voted=Exists(Upvote.objects.filter(user=request.user, reply=OuterRef("pk")))).order_by("-is_answer", "created_at", "pk")[:200]


@extend_schema(tags=["discussions"], responses=passthrough("DiscussionDetail"))
class DiscussionDetailView(APIView):
    permission_classes = ANY

    def get(self, request, pk):
        d, access = svc.get_discussion(request.user, pk)
        d.voted = Upvote.objects.filter(user=request.user, discussion=d).exists()
        replies = [reply_dict(r, access, request.user, d.course) for r in _replies(request, access, d)]
        return Response(discussion_dict(d, access, request.user, detail=True, replies=replies))

    @extend_schema(request=DiscussionEditSerializer)
    def patch(self, request, pk):
        d, access = svc.get_discussion(request.user, pk)
        if d.user_id != request.user.pk:
            raise Forbidden("Only the author can edit this post.")
        ser = DiscussionEditSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        for k, v in ser.validated_data.items():
            setattr(d, k, v)
        d.save()
        return Response(discussion_dict(d, access, request.user))

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        d, _ = svc.get_discussion(request.user, pk)
        if d.user_id != request.user.pk:
            raise Forbidden("Only the author can delete this post. Moderators can hide it instead.")
        d.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["discussions"], request=ReplyWriteSerializer, responses={201: passthrough("Reply")})
@throttled("messaging")
class ReplyCreateView(APIView):
    permission_classes = ANY

    def post(self, request, pk):
        d, access = svc.get_discussion(request.user, pk)
        ser = ReplyWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        r = svc.create_reply(request.user, d, access, ser.validated_data["body"])
        return Response(reply_dict(r, access, request.user, d.course), status=status.HTTP_201_CREATED)


@extend_schema(tags=["discussions"], responses=passthrough("Reply"))
class ReplyDetailView(APIView):
    permission_classes = ANY

    @extend_schema(request=ReplyWriteSerializer)
    def patch(self, request, pk):
        r, access = svc.get_reply(request.user, pk)
        if r.user_id != request.user.pk:
            raise Forbidden("Only the author can edit this reply.")
        ser = ReplyWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        r.body = ser.validated_data["body"]
        r.save(update_fields=["body", "updated_at"])
        return Response(reply_dict(r, access, request.user, r.discussion.course))

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        r, _ = svc.get_reply(request.user, pk)
        if r.user_id != request.user.pk:
            raise Forbidden("Only the author can delete this reply. Moderators can hide it instead.")
        d_id, was_answer = r.discussion_id, r.is_answer
        r.delete()
        svc.recount(d_id)
        if was_answer:
            Discussion.objects.filter(pk=d_id).update(is_resolved=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class _Toggle(APIView):
    """PUT = on, DELETE = off. Both idempotent."""
    permission_classes = ANY


@extend_schema(tags=["discussions"], request=None, responses=passthrough("UpvoteState"))
class DiscussionUpvoteView(_Toggle):
    def _go(self, request, pk, on):
        d, access = svc.get_discussion(request.user, pk)
        svc.set_upvote(request.user, discussion=d, on=on)
        d.refresh_from_db(fields=["upvote_count"])
        return Response({"has_upvoted": on, "upvote_count": d.upvote_count})

    def put(self, request, pk):
        return self._go(request, pk, True)

    def delete(self, request, pk):
        return self._go(request, pk, False)


@extend_schema(tags=["discussions"], request=None, responses=passthrough("UpvoteState"))
class ReplyUpvoteView(_Toggle):
    def _go(self, request, pk, on):
        r, access = svc.get_reply(request.user, pk)
        svc.set_upvote(request.user, reply=r, on=on)
        r.refresh_from_db(fields=["upvote_count"])
        return Response({"has_upvoted": on, "upvote_count": r.upvote_count})

    def put(self, request, pk):
        return self._go(request, pk, True)

    def delete(self, request, pk):
        return self._go(request, pk, False)


@extend_schema(tags=["discussions"], request=None, responses=passthrough("AnswerState"))
class ReplyAnswerView(_Toggle):
    """Mark / unmark the accepted answer (asker or course staff). One answer per thread; marking resolves the thread."""

    def _go(self, request, pk, on):
        r, access = svc.get_reply(request.user, pk)
        svc.mark_answer(request.user, r, access, on)
        return Response({"is_answer": on, "is_resolved": on})

    def put(self, request, pk):
        return self._go(request, pk, True)

    def delete(self, request, pk):
        return self._go(request, pk, False)


@extend_schema(tags=["discussions"], request=None, responses=passthrough("FlagState"))
class DiscussionPinView(_Toggle):
    def _go(self, request, pk, on):
        d, access = svc.get_discussion(request.user, pk)
        svc.set_flag(request.user, d, access, "is_pinned", on)
        return Response({"is_pinned": on})

    def put(self, request, pk):
        return self._go(request, pk, True)

    def delete(self, request, pk):
        return self._go(request, pk, False)


@extend_schema(tags=["discussions"], request=None, responses=passthrough("FlagState"))
class DiscussionResolveView(_Toggle):
    def _go(self, request, pk, on):
        d, access = svc.get_discussion(request.user, pk)
        svc.set_flag(request.user, d, access, "is_resolved", on)
        return Response({"is_resolved": on})

    def put(self, request, pk):
        return self._go(request, pk, True)

    def delete(self, request, pk):
        return self._go(request, pk, False)


@extend_schema(tags=["discussions"], request=ReportWriteSerializer, responses=passthrough("ReportState"))
@throttled("messaging")
class DiscussionReportView(APIView):
    permission_classes = ANY

    def post(self, request, pk):
        d, access = svc.get_discussion(request.user, pk)
        ser = ReportWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        created = svc.report(request.user, access, discussion=d, **ser.validated_data)
        return Response({"reported": True}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@extend_schema(tags=["discussions"], request=ReportWriteSerializer, responses=passthrough("ReportState"))
@throttled("messaging")
class ReplyReportView(APIView):
    permission_classes = ANY

    def post(self, request, pk):
        r, access = svc.get_reply(request.user, pk)
        ser = ReportWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        created = svc.report(request.user, access, reply=r, **ser.validated_data)
        return Response({"reported": True}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class _Moderate(APIView):
    permission_classes = ANY
    hide = True


@extend_schema(tags=["discussion-moderation"], request=None, responses=passthrough("ModerationState"))
class DiscussionHideView(_Moderate):
    def post(self, request, pk):
        d, access = svc.get_discussion(request.user, pk)
        svc.moderate(request.user, access, discussion=d, hide=self.hide)
        return Response({"is_hidden": self.hide})


class DiscussionRestoreView(DiscussionHideView):
    hide = False


@extend_schema(tags=["discussion-moderation"], request=None, responses=passthrough("ModerationState"))
class ReplyHideView(_Moderate):
    def post(self, request, pk):
        r, access = svc.get_reply(request.user, pk)
        svc.moderate(request.user, access, reply=r, hide=self.hide)
        return Response({"is_hidden": self.hide})


class ReplyRestoreView(ReplyHideView):
    hide = False


def _report_dict(r: ContentReport) -> dict:
    tgt = r.discussion or r.reply
    return {"id": r.pk, "status": r.status, "reason": r.reason, "details": r.details, "created_at": r.created_at, "reporter": r.reporter.name,
            "target": {"type": "discussion" if r.discussion_id else "reply", "id": tgt.pk, "body": tgt.body, "is_hidden": tgt.is_hidden, "author": tgt.user.name,
                       "discussion": r.discussion_id or r.reply.discussion_id}}


@extend_schema(tags=["discussion-moderation"], parameters=[OpenApiParameter("status", str, enum=["open", "dismissed", "actioned"])], responses=passthrough("ContentReport")(many=True))
class CourseReportsView(APIView):
    permission_classes = ANY

    def get(self, request, course_id):
        access = svc.discussion_access(request.user, course_id)
        if not access.can_moderate:
            raise Forbidden("Only the course staff or a moderator can view reports.")
        st = request.query_params.get("status", "open")
        qs = (ContentReport.objects.filter(Q(discussion__course=access.course) | Q(reply__discussion__course=access.course), status=st)
              .select_related("reporter", "discussion__user", "reply__user", "reply__discussion").order_by("-created_at", "-pk"))
        pager = StandardPagination()
        return pager.get_paginated_response([_report_dict(r) for r in pager.paginate_queryset(qs, request, view=self)])


@extend_schema(tags=["discussion-moderation"], request=ResolveReportSerializer, responses=passthrough("ContentReport"))
class ReportResolveView(APIView):
    permission_classes = ANY

    def post(self, request, pk):
        rep = ContentReport.objects.select_related("discussion__user", "reply__user", "reply__discussion", "reporter").filter(pk=pk).first()
        if not rep:
            raise NotFound()
        course_id = rep.discussion.course_id if rep.discussion_id else rep.reply.discussion.course_id
        access = svc.discussion_access(request.user, course_id)
        ser = ResolveReportSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rep = svc.resolve_report(request.user, rep, access, ser.validated_data["decision"])
        return Response(_report_dict(rep))
