"""Validation (input) and shaping (output) for learner tools. All free text is stripped of markup on the way in."""
import json

from rest_framework import serializers

from apps.common.sanitize import clean_text

from .models import ContentReport, Discussion, Highlight, LearnerGoal, Note, Reply

COLORS = ["yellow", "green", "blue", "pink", "orange"]


class PlainText(serializers.CharField):
    """Character field that strips markup and rejects blank-after-cleaning input."""

    def to_internal_value(self, data):
        v = clean_text(super().to_internal_value(data))
        if not v and not self.allow_blank:
            self.fail("blank")
        return v


class NoteWriteSerializer(serializers.Serializer):
    lesson = serializers.IntegerField()
    content = PlainText(max_length=5000)
    position_seconds = serializers.IntegerField(min_value=0, max_value=86400, default=0)


class NoteEditSerializer(serializers.Serializer):
    content = PlainText(max_length=5000, required=False)
    position_seconds = serializers.IntegerField(min_value=0, max_value=86400, required=False)


class BookmarkWriteSerializer(serializers.Serializer):
    lesson = serializers.IntegerField()
    position_seconds = serializers.IntegerField(min_value=0, max_value=86400, default=0)
    label = PlainText(max_length=120, required=False, allow_blank=True, default="")


class BookmarkEditSerializer(serializers.Serializer):
    label = PlainText(max_length=120, allow_blank=True)


class HighlightWriteSerializer(serializers.Serializer):
    lesson = serializers.IntegerField()
    text = PlainText(max_length=1000)
    note = PlainText(max_length=500, required=False, allow_blank=True, default="")
    color = serializers.ChoiceField(choices=COLORS, default="yellow")
    anchor = serializers.JSONField(required=False, default=dict)

    def validate_anchor(self, v):
        if not isinstance(v, dict) or len(json.dumps(v)) > 2000:
            raise serializers.ValidationError("anchor must be a small JSON object.")
        return v


class HighlightEditSerializer(serializers.Serializer):
    note = PlainText(max_length=500, required=False, allow_blank=True)
    color = serializers.ChoiceField(choices=COLORS, required=False)


class GoalSerializer(serializers.ModelSerializer):
    daily_minutes = serializers.IntegerField(min_value=5, max_value=720)

    class Meta:
        model = LearnerGoal
        fields = ("daily_minutes", "reminders_enabled", "reminder_time")

    def validate(self, a):
        if a.get("reminders_enabled") and not (a.get("reminder_time") or (self.instance and self.instance.reminder_time)):
            raise serializers.ValidationError({"reminder_time": "Set a reminder time to enable reminders."})
        return a


class DiscussionWriteSerializer(serializers.Serializer):
    title = PlainText(max_length=200)
    body = PlainText(max_length=5000)
    lesson = serializers.IntegerField(required=False, allow_null=True)


class DiscussionEditSerializer(serializers.Serializer):
    title = PlainText(max_length=200, required=False)
    body = PlainText(max_length=5000, required=False)


class ReplyWriteSerializer(serializers.Serializer):
    body = PlainText(max_length=5000)


class ReportWriteSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=[c[0] for c in ContentReport._meta.get_field("reason").choices])
    details = PlainText(max_length=500, required=False, allow_blank=True, default="")


class ResolveReportSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["dismiss", "hide"])


# ------------------------------------------------------------------ output
def note_dict(n: Note) -> dict:
    return {"id": n.pk, "lesson": n.lesson_id, "lesson_title": n.lesson.title, "section_title": n.lesson.section.title, "course": n.lesson.section.course_id,
            "content": n.content, "position_seconds": n.position_seconds, "created_at": n.created_at, "updated_at": n.updated_at}


def bookmark_dict(b) -> dict:
    return {"id": b.pk, "lesson": b.lesson_id, "lesson_title": b.lesson.title, "course": b.lesson.section.course_id, "position_seconds": b.position_seconds, "label": b.label, "created_at": b.created_at}


def highlight_dict(h: Highlight) -> dict:
    return {"id": h.pk, "lesson": h.lesson_id, "lesson_title": h.lesson.title, "course": h.lesson.section.course_id, "text": h.text, "note": h.note, "color": h.color, "anchor": h.anchor,
            "created_at": h.created_at}


def author_dict(user, course) -> dict:
    return {"id": user.pk, "name": user.name, "is_instructor": user.pk == course.teacher_id}


def discussion_dict(d: Discussion, access, viewer, *, detail=False, replies=None) -> dict:
    """`d` needs select_related(user, lesson, course); `voted` is annotated by the view."""
    out = {"id": d.pk, "course": d.course_id, "lesson": d.lesson_id, "lesson_title": d.lesson.title if d.lesson_id else None, "title": d.title, "body": d.body,
           "author": author_dict(d.user, d.course), "is_pinned": d.is_pinned, "is_resolved": d.is_resolved, "upvote_count": d.upvote_count, "reply_count": d.reply_count,
           "has_upvoted": bool(getattr(d, "voted", False)), "created_at": d.created_at, "updated_at": d.updated_at,
           "can_edit": d.user_id == viewer.pk, "can_moderate": access.can_moderate}
    if access.can_moderate:
        out["is_hidden"] = d.is_hidden
    if detail:
        out["replies"] = replies or []
    return out


def reply_dict(r: Reply, access, viewer, course) -> dict:
    out = {"id": r.pk, "discussion": r.discussion_id, "body": r.body, "author": author_dict(r.user, course), "is_answer": r.is_answer, "upvote_count": r.upvote_count,
           "has_upvoted": bool(getattr(r, "voted", False)), "created_at": r.created_at, "updated_at": r.updated_at, "can_edit": r.user_id == viewer.pk, "can_moderate": access.can_moderate}
    if access.can_moderate:
        out["is_hidden"] = r.is_hidden
    return out
