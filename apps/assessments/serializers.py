"""Request validation and response shaping. Answer keys and explanations are produced only by quiz.attempt_payload (release-aware)
or by the author-facing QuestionSerializer."""
from decimal import Decimal

from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.common.sanitize import clean_html, clean_text
from apps.common.uploads import signed_media_url

from .models import Assignment, AssignmentAttachment, AssignmentExtension, Question, Quiz, QuizRule, RubricCriterion, Submission

MARKS = dict(max_digits=6, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("9999"))


def passthrough(name):
    """Documentation-only serializer for responses that are assembled as plain dicts (keeps the OpenAPI schema warning-free)."""
    return type(name, (serializers.Serializer,), {"to_representation": lambda self, instance: instance})


def dec(v):
    """Decimals travel as strings (like every ModelSerializer decimal in this API), never floats."""
    return None if v is None else str(v)


def media_url(kind, obj_id, user, present):
    return signed_media_url(kind, obj_id, user.pk) if present and user is not None else None


# ------------------------------------------------------------------ question bank
class OptionInSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=500, allow_blank=False, trim_whitespace=True)
    is_correct = serializers.BooleanField(required=False, default=False)
    match_text = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class QuestionWriteSerializer(serializers.Serializer):
    course = serializers.IntegerField(required=False, allow_null=True)
    type = serializers.ChoiceField(choices=Question.Type.choices)
    text = serializers.CharField(max_length=10000)
    topic = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    difficulty = serializers.ChoiceField(choices=Question.Difficulty.choices, required=False, default="medium")
    marks = serializers.DecimalField(required=False, default=Decimal("1"), **{**MARKS, "min_value": Decimal("0.01")})
    negative_marks = serializers.DecimalField(required=False, default=Decimal("0"), **MARKS)
    explanation = serializers.CharField(required=False, allow_blank=True, default="", max_length=10000)
    hint = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)
    tags = serializers.ListField(child=serializers.CharField(max_length=50), required=False, default=list, max_length=20)
    config = serializers.DictField(required=False, default=dict)
    options = OptionInSerializer(many=True, required=False, default=list)
    is_active = serializers.BooleanField(required=False, default=True)


class QuestionSerializer(serializers.ModelSerializer):
    """Author/moderator view: INCLUDES the answer key."""

    options = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    audio_url = serializers.SerializerMethodField()
    owner_name = serializers.CharField(source="owner.name", read_only=True)

    class Meta:
        model = Question
        fields = ("id", "owner", "owner_name", "course", "topic", "difficulty", "type", "text", "marks", "negative_marks", "explanation", "hint", "tags", "config",
                  "is_active", "moderation", "options", "image_url", "audio_url", "created_at", "updated_at")

    def get_options(self, q):
        return [{"id": o.pk, "text": o.text, "is_correct": o.is_correct, "match_text": o.match_text, "position": o.position} for o in q.options.all()]

    def get_image_url(self, q):
        return media_url("question_image", q.pk, self.context.get("viewer"), q.image)

    def get_audio_url(self, q):
        return media_url("question_audio", q.pk, self.context.get("viewer"), q.audio)


class QuestionMediaSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["image", "audio"])
    file = serializers.FileField()


class ImportSerializer(serializers.Serializer):
    file = serializers.FileField()
    course = serializers.IntegerField(required=False, allow_null=True)
    skip_invalid = serializers.BooleanField(required=False, default=False)


class ModerationSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["approve", "flag", "remove"])
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate(self, a):
        if a["decision"] != "approve" and not a["reason"].strip():
            raise serializers.ValidationError({"reason": "A reason is required to flag or remove a question."})
        a["reason"] = clean_text(a["reason"])
        return a


# ------------------------------------------------------------------ quizzes
class QuizWriteSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=200)
    duration_minutes = serializers.IntegerField(min_value=1, max_value=1440, required=False, allow_null=True)
    pass_percent = serializers.IntegerField(min_value=0, max_value=100, required=False)
    max_attempts = serializers.IntegerField(min_value=1, max_value=100, required=False, allow_null=True)
    retake_cooldown_minutes = serializers.IntegerField(min_value=0, max_value=525600, required=False)

    class Meta:
        model = Quiz
        fields = ("title", "instructions", "kind", "duration_minutes", "pass_percent", "max_attempts", "shuffle_questions", "shuffle_options", "answer_visibility",
                  "results_release_at", "starts_at", "ends_at", "retake_cooldown_minutes", "retake_only_if_failed")

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v

    def validate_instructions(self, v):
        return clean_html(v)

    def validate(self, a):
        g = lambda k: a[k] if k in a else (getattr(self.instance, k) if self.instance else Quiz._meta.get_field(k).get_default())  # noqa: E731
        if g("starts_at") and g("ends_at") and g("ends_at") <= g("starts_at"):
            raise serializers.ValidationError({"ends_at": "Closing time must be after the opening time."})
        if g("answer_visibility") == "scheduled" and not g("results_release_at"):
            raise serializers.ValidationError({"results_release_at": "Required when answers are released on a schedule."})
        return a


class QuizTeacherSerializer(serializers.ModelSerializer):
    question_count = serializers.SerializerMethodField()
    rules = serializers.SerializerMethodField()

    class Meta:
        model = Quiz
        fields = ("id", "course", "title", "instructions", "kind", "duration_minutes", "pass_percent", "max_attempts", "shuffle_questions", "shuffle_options", "answer_visibility",
                  "results_release_at", "starts_at", "ends_at", "retake_cooldown_minutes", "retake_only_if_failed", "is_published", "question_count", "rules", "created_at", "updated_at")

    def get_question_count(self, q):
        return len(q.quiz_questions.all())

    def get_rules(self, q):
        return [{"id": r.pk, "difficulty": r.difficulty, "topic": r.topic, "tag": r.tag, "count": r.count, "marks_override": dec(r.marks_override)} for r in q.rules.all()]


class QuizQuestionItemSerializer(serializers.Serializer):
    question = serializers.IntegerField()
    marks_override = serializers.DecimalField(required=False, allow_null=True, default=None, **{**MARKS, "min_value": Decimal("0.01")})


class QuizQuestionsSerializer(serializers.Serializer):
    questions = QuizQuestionItemSerializer(many=True, max_length=200)


class QuizRuleSerializer(serializers.Serializer):
    difficulty = serializers.ChoiceField(choices=Question.Difficulty.choices, required=False, allow_blank=True, default="")
    topic = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    tag = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    count = serializers.IntegerField(min_value=1, max_value=200)
    marks_override = serializers.DecimalField(required=False, allow_null=True, default=None, **{**MARKS, "min_value": Decimal("0.01")})


class QuizRulesSerializer(serializers.Serializer):
    rules = QuizRuleSerializer(many=True, max_length=20)


class AttemptGradeSerializer(serializers.Serializer):
    position = serializers.IntegerField(min_value=1)
    marks = serializers.DecimalField(max_digits=7, decimal_places=2, min_value=Decimal("-9999"), max_value=Decimal("9999"))
    feedback = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    override = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate_feedback(self, v):
        return clean_text(v)

    def validate_reason(self, v):
        return clean_text(v)


class AssessmentReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)

    def validate_reason(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("A reason is required.")
        return v


# ------------------------------------------------------------------ student quiz input
class AnswerSerializer(serializers.Serializer):
    answer = serializers.JSONField(required=False, allow_null=True)
    marked_for_review = serializers.BooleanField(required=False)

    def validate(self, a):
        if "answer" not in a and "marked_for_review" not in a:
            raise serializers.ValidationError("Provide an answer and/or marked_for_review.")
        return a


class EventSerializer(serializers.Serializer):
    kind = serializers.CharField(max_length=20)


# ------------------------------------------------------------------ assignments
class AssignmentWriteSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=200)
    total_marks = serializers.DecimalField(max_digits=7, decimal_places=2, min_value=Decimal("0.01"), max_value=Decimal("100000"), required=False)
    pass_marks = serializers.DecimalField(max_digits=7, decimal_places=2, min_value=Decimal("0"), required=False, allow_null=True)
    late_penalty_percent = serializers.IntegerField(min_value=0, max_value=100, required=False)
    max_file_mb = serializers.IntegerField(min_value=1, max_value=1024, required=False)
    max_resubmissions = serializers.IntegerField(min_value=0, max_value=20, required=False)
    allowed_extensions = serializers.ListField(child=serializers.RegexField(r"^\.?[A-Za-z0-9]{1,8}$"), required=False, max_length=30)

    class Meta:
        model = Assignment
        fields = ("title", "instructions", "due_at", "total_marks", "pass_marks", "late_policy", "late_penalty_percent", "allowed_extensions", "max_file_mb", "allow_text",
                  "allow_link", "allow_files", "allow_resubmission", "max_resubmissions", "plagiarism_enabled", "show_plagiarism_to_student")

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v

    def validate_instructions(self, v):
        return clean_html(v)

    def validate_allowed_extensions(self, v):
        return sorted({(e if e.startswith(".") else "." + e).lower() for e in v})

    def validate(self, a):
        g = lambda k: a[k] if k in a else (getattr(self.instance, k) if self.instance else Assignment._meta.get_field(k).get_default())  # noqa: E731
        if g("pass_marks") is not None and g("total_marks") is not None and g("pass_marks") > g("total_marks"):
            raise serializers.ValidationError({"pass_marks": "Passing marks cannot exceed total marks."})
        if not (g("allow_text") or g("allow_link") or g("allow_files")):
            raise serializers.ValidationError("Allow at least one submission type.")
        return a


class AttachmentSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = AssignmentAttachment
        fields = ("id", "original_name", "url")

    def get_url(self, o) -> str | None:
        return media_url("assignment_attachment", o.pk, self.context.get("viewer"), o.file)


class RubricSerializer(serializers.ModelSerializer):
    class Meta:
        model = RubricCriterion
        fields = ("id", "title", "description", "max_points", "position")
        read_only_fields = ("id", "position")


class RubricInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    max_points = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=Decimal("0.01"))


class RubricSetSerializer(serializers.Serializer):
    criteria = RubricInputSerializer(many=True, max_length=30)


class AttachmentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()


class AssignmentTeacherSerializer(serializers.ModelSerializer):
    attachments = serializers.SerializerMethodField()
    rubric = RubricSerializer(many=True, read_only=True)
    submission_count = serializers.IntegerField(read_only=True, required=False)

    class Meta:
        model = Assignment
        fields = ("id", "course", *AssignmentWriteSerializer.Meta.fields, "is_published", "attachments", "rubric", "submission_count", "created_at", "updated_at")

    @extend_schema_field(AttachmentSerializer(many=True))
    def get_attachments(self, a):
        return AttachmentSerializer(a.attachments.all(), many=True, context=self.context).data


class SubmissionInputSerializer(serializers.Serializer):
    text = serializers.CharField(required=False, allow_blank=True, default="", max_length=60000)
    link = serializers.CharField(required=False, allow_blank=True, default="", max_length=600)
    files = serializers.ListField(child=serializers.FileField(), required=False, default=list, max_length=10)


class SubmissionEditSerializer(serializers.Serializer):
    text = serializers.CharField(required=False, allow_blank=True, max_length=60000)
    link = serializers.CharField(required=False, allow_blank=True, max_length=600)
    files = serializers.ListField(child=serializers.FileField(), required=False, default=list, max_length=10)
    remove_files = serializers.ListField(child=serializers.IntegerField(), required=False, default=list, max_length=10)


class RubricScoreInSerializer(serializers.Serializer):
    criterion = serializers.IntegerField()
    points = serializers.DecimalField(max_digits=7, decimal_places=2)
    comment = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class SubmissionGradeSerializer(serializers.Serializer):
    marks = serializers.DecimalField(max_digits=8, decimal_places=2, required=False, allow_null=True, default=None)
    rubric = RubricScoreInSerializer(many=True, required=False, default=list)
    feedback = serializers.CharField(max_length=5000, required=False, allow_blank=True, default="")
    expected_version = serializers.IntegerField(required=False, allow_null=True, default=None)
    override = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate(self, a):
        if a["marks"] is None and not a["rubric"]:
            raise serializers.ValidationError("Provide marks or rubric scores.")
        a["feedback"], a["reason"] = clean_text(a["feedback"]), clean_text(a["reason"])
        return a


class BulkGradeSerializer(serializers.Serializer):
    grades = serializers.ListField(child=serializers.DictField(), min_length=1, max_length=200)


class ResubmissionRequestSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")


class ExtensionSerializer(serializers.Serializer):
    user = serializers.IntegerField()
    new_due_at = serializers.DateTimeField()
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate_new_due_at(self, v):
        if v <= timezone.now():
            raise serializers.ValidationError("The new deadline must be in the future.")
        return v


class ExtensionOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssignmentExtension
        fields = ("id", "user", "new_due_at", "reason", "granted_by")


class CommentInSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=3000)
    anchor = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class CommentOutSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    author = serializers.IntegerField(source="author_id")
    author_name = serializers.CharField(source="author.name")
    text = serializers.CharField()
    anchor = serializers.CharField()
    created_at = serializers.DateTimeField()


# ------------------------------------------------------------------ shaping (dict builders shared by student/teacher/admin views)
def submission_dict(s: Submission, *, viewer, grader=False, show_plagiarism=False) -> dict:
    a = s.assignment
    out = {"id": s.pk, "assignment": s.assignment_id, "attempt_no": s.attempt_no, "status": s.status, "text": s.text, "link_url": s.link_url, "link_provider": s.link_provider,
           "is_late": s.is_late, "submitted_at": s.submitted_at, "edited_at": s.edited_at, "marks": dec(s.marks), "raw_marks": dec(s.raw_marks) if s.status == "graded" else None, "total_marks": dec(a.total_marks), "feedback": s.feedback if s.status != "submitted" else "",
           "graded_at": s.graded_at, "version": s.version,
           "files": [{"id": f.pk, "name": f.original_name, "size_bytes": f.size_bytes, "url": signed_media_url("submission_file", f.pk, viewer.pk)} for f in s.files.all()],
           "rubric_scores": [{"criterion": r.criterion_id, "points": dec(r.points), "comment": r.comment} for r in s.rubric_scores.all()] if s.status in ("graded", "resubmit_requested") or grader else []}
    if grader:
        out.update({"user": s.user_id, "user_name": s.user.name, "user_email": s.user.email, "graded_by": s.graded_by_id, "feedback": s.feedback})
    if grader or (show_plagiarism and a.show_plagiarism_to_student and a.plagiarism_enabled):
        out.update({"plagiarism_score": dec(s.plagiarism_score), "plagiarism_status": s.plagiarism_status or ("not_checked" if a.plagiarism_enabled else "disabled")})
    return out
