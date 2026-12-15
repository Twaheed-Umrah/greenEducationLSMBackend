"""Teacher/assistant authoring and grading. Objects are authorised against their course (owner / delegated staff); anything else is a 404."""
import io
import tempfile
import zipfile

from django.db.models import Count, OuterRef, Q, Subquery
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Course
from apps.common import exports
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.common.permissions import IsApprovedTeacher, require
from apps.common.throttling import throttled
from apps.common.uploads import validate_upload

from . import assignments as asg
from . import authoring, bank, plagiarism
from . import quiz as quizsvc
from .access import can_author, can_grade
from .models import Assignment, AssignmentAttachment, AssignmentExtension, Attempt, Question, Quiz, Submission, SubmissionComment
from .serializers import (AssignmentTeacherSerializer, AssignmentWriteSerializer, AttachmentSerializer, AttachmentUploadSerializer, AttemptGradeSerializer, BulkGradeSerializer,
                          CommentInSerializer, CommentOutSerializer, ExtensionOutSerializer, ExtensionSerializer, ImportSerializer, QuestionMediaSerializer, QuestionSerializer,
                          QuestionWriteSerializer, QuizQuestionsSerializer, QuizRulesSerializer, QuizTeacherSerializer, QuizWriteSerializer, AssessmentReasonSerializer,
                          ResubmissionRequestSerializer, RubricSerializer, RubricSetSerializer, SubmissionGradeSerializer, dec, passthrough, submission_dict)

PERMS = [IsAuthenticated, IsApprovedTeacher]
Obj = passthrough
MAX_ZIP_BYTES = 500 * 1024 * 1024


def _ctx(request):
    return {"viewer": request.user, "request": request}


def _gradable_course_ids(user):
    return Course.objects.filter(Q(teacher=user) | Q(staff__user=user, staff__can_grade=True), deleted_at__isnull=True).values("pk")


# ================================================================== question bank
def _question_data(q: Question) -> dict:
    return {"course": q.course, "type": q.type, "text": q.text, "topic": q.topic, "difficulty": q.difficulty, "marks": q.marks, "negative_marks": q.negative_marks,
            "explanation": q.explanation, "hint": q.hint, "tags": list(q.tags or []), "config": dict(q.config or {}), "is_active": q.is_active,
            "options": [{"text": o.text, "is_correct": o.is_correct, "match_text": o.match_text} for o in q.options.all()]}


def _filtered_questions(request, qs):
    p = request.query_params
    for key in ("type", "difficulty", "moderation"):
        if p.get(key):
            qs = qs.filter(**{key: p[key]})
    if p.get("course"):
        qs = qs.filter(course_id=p["course"]) if p["course"].isdigit() else qs.none()
    if p.get("scope") == "global":
        qs = qs.filter(course__isnull=True)
    if p.get("topic"):
        qs = qs.filter(topic__iexact=p["topic"])
    if p.get("tag"):
        qs = qs.filter(tags__contains=[p["tag"]])
    if p.get("is_active") in ("true", "false"):
        qs = qs.filter(is_active=p["is_active"] == "true")
    if p.get("q"):
        qs = qs.filter(Q(text__icontains=p["q"]) | Q(topic__icontains=p["q"]))
    return qs


QUESTION_PARAMS = [OpenApiParameter("type", str), OpenApiParameter("difficulty", str), OpenApiParameter("moderation", str), OpenApiParameter("course", int),
                   OpenApiParameter("scope", str, description="global = questions without a course"), OpenApiParameter("topic", str), OpenApiParameter("tag", str),
                   OpenApiParameter("is_active", bool), OpenApiParameter("q", str, description="text/topic search")]


QUESTION_ADMIN_PERMS = [IsAuthenticated, require("question.view")]


@extend_schema(tags=["teacher-questions"])
class TeacherQuestionListCreateView(generics.ListCreateAPIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [cls() for cls in PERMS]
        return [cls() for cls in QUESTION_ADMIN_PERMS]
    ordering_fields = ["created_at", "updated_at", "difficulty", "marks"]
    ordering = ["-created_at"]

    def get_serializer_class(self):
        return QuestionWriteSerializer if self.request.method == "POST" else QuestionSerializer

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "viewer": self.request.user}

    def get_queryset(self):
        qs = authoring.questions_for(self.request.user).select_related("owner").prefetch_related("options")
        return _filtered_questions(self.request, qs)

    @extend_schema(parameters=QUESTION_PARAMS, responses=QuestionSerializer(many=True))
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(request=QuestionWriteSerializer, responses={201: QuestionSerializer})
    def post(self, request, *args, **kwargs):
        ser = QuestionWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = dict(ser.validated_data)
        d["course"] = authoring.course_for_author(request.user, d["course"]) if d.get("course") else None
        q = bank.save_question(request.user, d)
        log_action(request.user, "question.create", q, course=q.course_id)
        return Response(QuestionSerializer(q, context=_ctx(request)).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-questions"])
class TeacherQuestionDetailView(APIView):
    permission_classes = QUESTION_ADMIN_PERMS

    @extend_schema(responses=QuestionSerializer)
    def get(self, request, pk):
        return Response(QuestionSerializer(authoring.question_for_author(request.user, pk), context=_ctx(request)).data)

    @extend_schema(request=QuestionWriteSerializer, responses=QuestionSerializer)
    def patch(self, request, pk):
        q = authoring.question_for_author(request.user, pk)
        if q.moderation == "removed":
            raise Conflict("This question was removed by a moderator and cannot be edited.", "question_removed")
        ser = QuestionWriteSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = {**_question_data(q), **ser.validated_data}
        if "course" in ser.validated_data:
            d["course"] = authoring.course_for_author(request.user, d["course"]) if d["course"] else None
        if "type" in ser.validated_data and ser.validated_data["type"] != q.type and "options" not in ser.validated_data:
            d["options"] = []  # a type change never carries the old options over
        q = bank.save_question(request.user, d, q)
        log_action(request.user, "question.update", q, fields=sorted(ser.validated_data))
        return Response(QuestionSerializer(authoring.question_for_author(request.user, q.pk), context=_ctx(request)).data)

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        """Retires the question (kept so existing quizzes and past attempts stay intact); it is no longer served in new attempts."""
        q = authoring.question_for_author(request.user, pk)
        if q.is_active:
            q.is_active = False
            q.save(update_fields=["is_active", "updated_at"])
            log_action(request.user, "question.deactivate", q)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-questions"], request=None, responses={201: QuestionSerializer})
class TeacherQuestionDuplicateView(APIView):
    permission_classes = QUESTION_ADMIN_PERMS

    def post(self, request, pk):
        copy = authoring.duplicate_question(request.user, authoring.question_for_author(request.user, pk))
        return Response(QuestionSerializer(copy, context=_ctx(request)).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-questions"])
@throttled("upload")
class TeacherQuestionMediaView(APIView):
    permission_classes = QUESTION_ADMIN_PERMS
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(request={"multipart/form-data": QuestionMediaSerializer}, responses=QuestionSerializer)
    def post(self, request, pk):
        q = authoring.question_for_author(request.user, pk)
        ser = QuestionMediaSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        kind, f = ser.validated_data["kind"], ser.validated_data["file"]
        validate_upload(f, kind)
        getattr(q, kind).delete(save=False)
        setattr(q, kind, f)
        q.save(update_fields=[kind, "updated_at"])
        log_action(request.user, "question.media", q, kind=kind)
        return Response(QuestionSerializer(q, context=_ctx(request)).data)

    @extend_schema(parameters=[OpenApiParameter("kind", str, required=True, enum=["image", "audio"])], responses={204: None})
    def delete(self, request, pk):
        q = authoring.question_for_author(request.user, pk)
        kind = request.query_params.get("kind")
        if kind not in ("image", "audio"):
            raise ServiceError("kind must be image or audio.", "validation_error", 400)
        getattr(q, kind).delete(save=False)
        setattr(q, kind, "")
        q.save(update_fields=[kind, "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-questions"], request={"multipart/form-data": ImportSerializer}, responses=Obj("QuestionImportResult"))
@throttled("bulk")
class TeacherQuestionImportView(APIView):
    """CSV/XLSX import. All rows are validated first; with skip_invalid=false any bad row rejects the whole file with row-level errors."""

    permission_classes = QUESTION_ADMIN_PERMS
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        ser = ImportSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        course = authoring.course_for_author(request.user, d["course"]) if d.get("course") else None
        res = bank.import_questions(request.user, course, d["file"], skip_invalid=d["skip_invalid"])
        log_action(request.user, "question.import", None, created=res["created"], skipped=res["skipped"], course=course.pk if course else None)
        return Response(res, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-questions"], parameters=[OpenApiParameter("fmt", str, enum=["csv", "xlsx"]), *QUESTION_PARAMS], responses={200: bytes})
class TeacherQuestionExportView(APIView):
    permission_classes = QUESTION_ADMIN_PERMS

    def get(self, request):
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        qs = _filtered_questions(request, authoring.questions_for(request.user)).order_by("id")
        headers, rows = bank.export_rows(qs[:5000])
        log_action(request.user, "question.export", None, rows=len(rows))
        return exports.export_response(fmt, headers, rows, filename="questions", title="Questions")


@extend_schema(tags=["teacher-questions"], responses={200: bytes})
class TeacherQuestionTemplateView(APIView):
    """Blank import template with one worked example per question family."""

    permission_classes = QUESTION_ADMIN_PERMS

    def get(self, request):
        ex = [["single", "Capital of France?", "Paris", "Rome", "Berlin", "", "", "", "", "", "", "", "1", "1", "0", "easy", "geography", "europe,capitals", "Paris is the capital.", ""],
              ["multiple", "Select prime numbers", "2", "3", "4", "5", "", "", "", "", "", "", "1,2,4", "2", "0.5", "medium", "maths", "primes", "", ""],
              ["fill_blank", "The sky is ___ and grass is ___", "", "", "", "", "", "", "", "", "", "", "blue;green", "2", "0", "easy", "", "", "", ""],
              ["matching", "Match country and capital", "India|Delhi", "Japan|Tokyo", "", "", "", "", "", "", "", "", "", "2", "0", "medium", "", "", "", ""]]
        return exports.export_response("csv", bank.TEMPLATE_HEADER, ex, filename="question-import-template", title="Template")


# ================================================================== quizzes
def _quiz_qs():
    return Quiz.objects.select_related("course").prefetch_related("quiz_questions", "rules")


@extend_schema(tags=["teacher-quizzes"])
class TeacherCourseQuizListCreateView(generics.ListCreateAPIView):
    permission_classes = PERMS
    ordering = ["-created_at"]
    filterset_fields = ["kind", "is_published"]

    def get_serializer_class(self):
        return QuizWriteSerializer if self.request.method == "POST" else QuizTeacherSerializer

    def get_queryset(self):
        c = authoring.course_for_grader(self.request.user, self.kwargs["course_id"])
        return _quiz_qs().filter(course=c)

    @extend_schema(request=QuizWriteSerializer, responses={201: QuizTeacherSerializer})
    def post(self, request, course_id):
        c = authoring.course_for_author(request.user, course_id)
        ser = QuizWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        q = Quiz.objects.create(course=c, created_by=request.user, **ser.validated_data)
        log_action(request.user, "quiz.create", q, course=c.pk)
        return Response(QuizTeacherSerializer(_quiz_qs().get(pk=q.pk)).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-quizzes"])
class TeacherQuizDetailView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=QuizTeacherSerializer)
    def get(self, request, pk):
        authoring.quiz_for_author(request.user, pk, grade=True)
        return Response(QuizTeacherSerializer(_quiz_qs().get(pk=pk)).data)

    @extend_schema(request=QuizWriteSerializer, responses=QuizTeacherSerializer)
    def patch(self, request, pk):
        q = authoring.quiz_for_author(request.user, pk)
        ser = QuizWriteSerializer(q, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        if q.is_published and authoring.publish_problems(q):
            raise Conflict("That change would leave the published quiz invalid.", "quiz_not_publishable", details={"problems": authoring.publish_problems(q)})
        log_action(request.user, "quiz.update", q, fields=sorted(ser.validated_data))
        return Response(QuizTeacherSerializer(_quiz_qs().get(pk=pk)).data)

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        authoring.delete_quiz(request.user, authoring.quiz_for_author(request.user, pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-quizzes"])
class TeacherQuizQuestionsView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=Obj("QuizQuestionList")(many=True))
    def get(self, request, pk):
        quiz = authoring.quiz_for_author(request.user, pk)
        rows = quiz.quiz_questions.select_related("question").prefetch_related("question__options")
        return Response([{"position": r.position, "marks_override": dec(r.marks_override), "question": QuestionSerializer(r.question, context=_ctx(request)).data} for r in rows])

    @extend_schema(request=QuizQuestionsSerializer, responses=Obj("QuizQuestionList")(many=True))
    def put(self, request, pk):
        quiz = authoring.quiz_for_author(request.user, pk)
        ser = QuizQuestionsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        authoring.set_quiz_questions(request.user, quiz, ser.validated_data["questions"])
        if quiz.is_published and authoring.publish_problems(quiz):
            raise Conflict("A published quiz must keep at least one question or rule.", "quiz_not_publishable", details={"problems": authoring.publish_problems(quiz)})
        return self.get(request, pk)


@extend_schema(tags=["teacher-quizzes"])
class TeacherQuizRulesView(APIView):
    permission_classes = PERMS

    @extend_schema(request=QuizRulesSerializer, responses=Obj("QuizRuleList"))
    def put(self, request, pk):
        quiz = authoring.quiz_for_author(request.user, pk)
        ser = QuizRulesSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        authoring.set_quiz_rules(request.user, quiz, ser.validated_data["rules"])
        if quiz.is_published and authoring.publish_problems(quiz):
            raise Conflict("The rules no longer fit the question bank.", "quiz_not_publishable", details={"problems": authoring.publish_problems(quiz)})
        return Response(QuizTeacherSerializer(_quiz_qs().get(pk=pk)).data["rules"])


@extend_schema(tags=["teacher-quizzes"], request=None, responses=QuizTeacherSerializer)
class TeacherQuizActionView(APIView):
    """publish | unpublish | duplicate"""

    permission_classes = PERMS

    def post(self, request, pk, action):
        quiz = authoring.quiz_for_author(request.user, pk)
        if action == "publish":
            authoring.publish_quiz(request.user, quiz)
        elif action == "unpublish":
            authoring.unpublish_quiz(request.user, quiz)
        elif action == "duplicate":
            copy = authoring.duplicate_quiz(request.user, quiz)
            return Response(QuizTeacherSerializer(_quiz_qs().get(pk=copy.pk)).data, status=status.HTTP_201_CREATED)
        else:
            raise NotFound()
        return Response(QuizTeacherSerializer(_quiz_qs().get(pk=pk)).data)


@extend_schema(tags=["teacher-quizzes"], responses=Obj("QuizAnalytics"))
class TeacherQuizAnalyticsView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        return Response(authoring.quiz_analytics(authoring.quiz_for_author(request.user, pk, grade=True)))


def attempt_row(a: Attempt) -> dict:
    return {"id": a.pk, "quiz": a.quiz_id, "quiz_title": a.quiz.title, "user": a.user_id, "user_name": a.user.name, "user_email": a.user.email, "number": a.number, "status": a.status,
            "started_at": a.started_at, "submitted_at": a.submitted_at, "score": dec(a.score), "max_score": dec(a.max_score), "percent": dec(a.percent), "passed": a.passed,
            "needs_manual_grading": a.needs_manual_grading, "flag_count": len(a.suspicious_flags or []), "ip_address": a.ip_address}


def filter_attempts(request, qs):
    p = request.query_params
    if p.get("status"):
        qs = qs.filter(status=p["status"])
    if p.get("user") and p["user"].isdigit():
        qs = qs.filter(user_id=p["user"])
    if p.get("needs_manual_grading") in ("true", "false"):
        qs = qs.filter(needs_manual_grading=p["needs_manual_grading"] == "true")
    if p.get("flagged") == "true":
        qs = qs.exclude(suspicious_flags=[])
    if p.get("passed") in ("true", "false"):
        qs = qs.filter(passed=p["passed"] == "true")
    if p.get("q"):
        qs = qs.filter(Q(user__email__icontains=p["q"]) | Q(user__name__icontains=p["q"]))
    return qs


ATTEMPT_PARAMS = [OpenApiParameter("status", str), OpenApiParameter("user", int), OpenApiParameter("needs_manual_grading", bool), OpenApiParameter("flagged", bool),
                  OpenApiParameter("passed", bool), OpenApiParameter("q", str, description="learner name/email")]


@extend_schema(tags=["teacher-quizzes"], parameters=ATTEMPT_PARAMS, responses=Obj("AttemptRow")(many=True))
class TeacherQuizAttemptsView(generics.ListAPIView):
    permission_classes = PERMS
    serializer_class = Obj("AttemptRow")
    ordering_fields = ["started_at", "percent", "submitted_at"]
    ordering = ["-started_at"]

    def get_queryset(self):
        quiz = authoring.quiz_for_author(self.request.user, self.kwargs["pk"], grade=True)
        return filter_attempts(self.request, Attempt.objects.filter(quiz=quiz).select_related("user", "quiz"))

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        return self.get_paginated_response([attempt_row(a) for a in page])


@extend_schema(tags=["teacher-quizzes"], parameters=[OpenApiParameter("fmt", str, enum=["csv", "xlsx"])], responses={200: bytes})
class TeacherQuizAttemptsExportView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        quiz = authoring.quiz_for_author(request.user, pk, grade=True)
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        qs = Attempt.objects.filter(quiz=quiz).select_related("user").order_by("user_id", "number")
        rows = [[a.user.name, a.user.email, a.number, a.status, a.submitted_at.isoformat() if a.submitted_at else "", a.score, a.max_score, a.percent, a.passed, len(a.suspicious_flags or [])]
                for a in qs]
        log_action(request.user, "quiz.attempts_export", quiz, rows=len(rows))
        return exports.export_response(fmt, ["Learner", "Email", "Attempt", "Status", "Submitted at", "Score", "Max score", "Percent", "Passed", "Flags"], rows,
                                       filename=f"quiz-{quiz.pk}-attempts", title="Attempts")


def _attempt_for_grader(user, pk) -> Attempt:
    a = Attempt.objects.select_related("quiz__course__teacher", "user").filter(pk=pk).first()
    if not a or not (can_grade(user, a.quiz.course) or can_author(user, a.quiz.course)):
        raise NotFound("Attempt not found.")
    return a


@extend_schema(tags=["teacher-quizzes"], responses=Obj("AttemptFull"))
class TeacherAttemptDetailView(APIView):
    """Full attempt WITH answer key (grader view)."""

    permission_classes = PERMS

    def get(self, request, pk):
        a = _attempt_for_grader(request.user, pk)
        return Response({**attempt_row(a), **quizsvc.attempt_payload(a, staff=True, viewer=request.user)})


@extend_schema(tags=["teacher-quizzes"], request=AttemptGradeSerializer, responses=Obj("AttemptFull"))
class TeacherAttemptGradeView(APIView):
    permission_classes = PERMS

    def post(self, request, pk):
        a = _attempt_for_grader(request.user, pk)
        ser = AttemptGradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        a = quizsvc.grade_answer_manually(request.user, a, d["position"], d["marks"], d["feedback"], override=d["override"], reason=d["reason"])
        return Response({**attempt_row(a), **quizsvc.attempt_payload(a, staff=True, viewer=request.user)})


@extend_schema(tags=["teacher-quizzes"], request=AssessmentReasonSerializer, responses=Obj("AttemptRow"))
class TeacherAttemptResetView(APIView):
    """Gives the learner that attempt back (it stops counting against max_attempts). Audited with the reason."""

    permission_classes = PERMS

    def post(self, request, pk):
        a = _attempt_for_grader(request.user, pk)
        ser = AssessmentReasonSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(attempt_row(quizsvc.reset_attempt(request.user, a, ser.validated_data["reason"])))


@extend_schema(tags=["teacher-quizzes"], parameters=[OpenApiParameter("course", int), OpenApiParameter("quiz", int)], responses=Obj("AttemptRow")(many=True))
class TeacherGradingQueueView(generics.ListAPIView):
    """Attempts waiting for manual grading (long/coding/short-without-key answers), oldest first."""

    permission_classes = PERMS
    serializer_class = Obj("AttemptRow")
    filter_backends = []

    def get_queryset(self):
        qs = Attempt.objects.filter(status="submitted", quiz__course_id__in=_gradable_course_ids(self.request.user)).select_related("user", "quiz").order_by("submitted_at", "id")
        p = self.request.query_params
        if p.get("course", "").isdigit():
            qs = qs.filter(quiz__course_id=p["course"])
        if p.get("quiz", "").isdigit():
            qs = qs.filter(quiz_id=p["quiz"])
        return qs

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([attempt_row(a) for a in page])


# ================================================================== assignments
def _assignment_qs():
    return Assignment.objects.select_related("course").prefetch_related("attachments", "rubric").annotate(submission_count=Count("submissions", distinct=True))


@extend_schema(tags=["teacher-assignments"])
class TeacherCourseAssignmentListCreateView(generics.ListCreateAPIView):
    permission_classes = PERMS
    ordering = ["-created_at"]
    filterset_fields = ["is_published"]

    def get_serializer_class(self):
        return AssignmentWriteSerializer if self.request.method == "POST" else AssignmentTeacherSerializer

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "viewer": self.request.user}

    def get_queryset(self):
        c = authoring.course_for_grader(self.request.user, self.kwargs["course_id"])
        return _assignment_qs().filter(course=c)

    @extend_schema(request=AssignmentWriteSerializer, responses={201: AssignmentTeacherSerializer})
    def post(self, request, course_id):
        c = authoring.course_for_author(request.user, course_id)
        ser = AssignmentWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        a = Assignment.objects.create(course=c, created_by=request.user, **ser.validated_data)
        log_action(request.user, "assignment.create", a, course=c.pk)
        return Response(AssignmentTeacherSerializer(_assignment_qs().get(pk=a.pk), context=_ctx(request)).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-assignments"])
class TeacherAssignmentDetailView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=AssignmentTeacherSerializer)
    def get(self, request, pk):
        authoring.assignment_for_author(request.user, pk, grade=True)
        return Response(AssignmentTeacherSerializer(_assignment_qs().get(pk=pk), context=_ctx(request)).data)

    @extend_schema(request=AssignmentWriteSerializer, responses=AssignmentTeacherSerializer)
    def patch(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk)
        ser = AssignmentWriteSerializer(a, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        log_action(request.user, "assignment.update", a, fields=sorted(ser.validated_data))
        return Response(AssignmentTeacherSerializer(_assignment_qs().get(pk=pk), context=_ctx(request)).data)

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk)
        if a.submissions.exists():
            raise Conflict("This assignment has submissions and cannot be deleted. Unpublish it instead.", "has_submissions")
        log_action(request.user, "assignment.delete", a)
        a.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-assignments"], request=None, responses=AssignmentTeacherSerializer)
class TeacherAssignmentActionView(APIView):
    """publish | unpublish"""

    permission_classes = PERMS

    def post(self, request, pk, action):
        a = authoring.assignment_for_author(request.user, pk)
        if action not in ("publish", "unpublish"):
            raise NotFound()
        want = action == "publish"
        if a.is_published != want:
            a.is_published = want
            a.save(update_fields=["is_published", "updated_at"])
            log_action(request.user, f"assignment.{action}", a)
        return Response(AssignmentTeacherSerializer(_assignment_qs().get(pk=pk), context=_ctx(request)).data)


@extend_schema(tags=["teacher-assignments"])
class TeacherAssignmentAttachmentView(APIView):
    permission_classes = PERMS
    parser_classes = [MultiPartParser, FormParser]
    MAX_ATTACHMENTS = 10

    @extend_schema(request={"multipart/form-data": AttachmentUploadSerializer}, responses={201: AttachmentSerializer})
    def post(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk)
        ser = AttachmentUploadSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        f = ser.validated_data["file"]
        if a.attachments.count() >= self.MAX_ATTACHMENTS:
            raise ServiceError(f"At most {self.MAX_ATTACHMENTS} attachments.", "too_many_files", 400)
        ext = (f.name or "").rsplit(".", 1)[-1].lower() if "." in (f.name or "") else ""
        cat = "image" if ext in ("jpg", "jpeg", "png", "webp", "gif") else "video" if ext in ("mp4", "webm", "mov", "mkv") else "document"
        name = validate_upload(f, cat)
        att = AssignmentAttachment.objects.create(assignment=a, file=f, original_name=name)
        log_action(request.user, "assignment.attachment_add", a, name=name)
        return Response(AttachmentSerializer(att, context=_ctx(request)).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-assignments"], responses={204: None})
class TeacherAssignmentAttachmentDeleteView(APIView):
    permission_classes = PERMS

    def delete(self, request, pk, attachment_id):
        a = authoring.assignment_for_author(request.user, pk)
        att = get_object_or_404(AssignmentAttachment, pk=attachment_id, assignment=a)
        att.file.delete(save=False)
        att.delete()
        log_action(request.user, "assignment.attachment_remove", a, attachment=attachment_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-assignments"])
class TeacherAssignmentRubricView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=RubricSerializer(many=True))
    def get(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        return Response(RubricSerializer(a.rubric.all(), many=True).data)

    @extend_schema(request=RubricSetSerializer, responses=RubricSerializer(many=True))
    def put(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk)
        ser = RubricSetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(RubricSerializer(authoring.set_rubric(request.user, a, ser.validated_data["criteria"]), many=True).data)


def _submission_qs():
    return Submission.objects.select_related("assignment__course__teacher", "user", "graded_by").prefetch_related("files", "rubric_scores")


def _sub_for_grader(user, pk) -> Submission:
    s = _submission_qs().filter(pk=pk).first()
    if not s or not (can_grade(user, s.assignment.course) or can_author(user, s.assignment.course)):
        raise NotFound("Submission not found.")
    return s


@extend_schema(tags=["teacher-assignments"], responses=Obj("SubmissionRow")(many=True),
               parameters=[OpenApiParameter("status", str), OpenApiParameter("late", bool), OpenApiParameter("latest", bool, description="only each learner's newest attempt"),
                           OpenApiParameter("q", str, description="learner name/email")])
class TeacherAssignmentSubmissionsView(generics.ListAPIView):
    permission_classes = PERMS
    serializer_class = Obj("SubmissionRow")
    ordering_fields = ["submitted_at", "marks"]
    ordering = ["-submitted_at"]

    def get_queryset(self):
        a = authoring.assignment_for_author(self.request.user, self.kwargs["pk"], grade=True)
        qs = _submission_qs().filter(assignment=a)
        p = self.request.query_params
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("late") in ("true", "false"):
            qs = qs.filter(is_late=p["late"] == "true")
        if p.get("latest") == "true":
            qs = qs.filter(attempt_no=Subquery(Submission.objects.filter(assignment=a, user=OuterRef("user")).order_by("-attempt_no").values("attempt_no")[:1]))
        if p.get("q"):
            qs = qs.filter(Q(user__email__icontains=p["q"]) | Q(user__name__icontains=p["q"]))
        return qs

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        return self.get_paginated_response([submission_dict(s, viewer=request.user, grader=True) for s in page])


@extend_schema(tags=["teacher-assignments"], responses=Obj("SubmissionRow"))
class TeacherSubmissionDetailView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        return Response(submission_dict(s, viewer=request.user, grader=True))


def _grade_kwargs(d):
    rubric = {r["criterion"]: {"points": r["points"], "comment": r["comment"]} for r in d["rubric"]} if d["rubric"] else None
    return {"marks": d["marks"], "rubric": rubric, "feedback": d["feedback"], "expected_version": d["expected_version"], "override": d["override"], "reason": d["reason"]}


@extend_schema(tags=["teacher-assignments"], request=SubmissionGradeSerializer, responses=Obj("SubmissionRow"))
class TeacherSubmissionGradeView(APIView):
    """Marks and/or rubric scores. A graded submission can only be changed with override=true + reason (audited, with history).
    Send expected_version to detect a concurrent grader (409 stale_grade)."""

    permission_classes = PERMS

    def post(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        ser = SubmissionGradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        asg.grade_submission(request.user, s, **_grade_kwargs(ser.validated_data))
        return Response(submission_dict(_sub_for_grader(request.user, pk), viewer=request.user, grader=True))


@extend_schema(tags=["teacher-assignments"], request=ResubmissionRequestSerializer, responses=Obj("SubmissionRow"))
class TeacherSubmissionResubmitView(APIView):
    permission_classes = PERMS

    def post(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        ser = ResubmissionRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        asg.request_resubmission(request.user, s, ser.validated_data["note"])
        return Response(submission_dict(_sub_for_grader(request.user, pk), viewer=request.user, grader=True))


@extend_schema(tags=["teacher-assignments"])
class TeacherSubmissionCommentsView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=CommentOutSerializer(many=True))
    def get(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        return Response(CommentOutSerializer(SubmissionComment.objects.filter(submission=s).select_related("author").order_by("created_at", "id"), many=True).data)

    @extend_schema(request=CommentInSerializer, responses={201: CommentOutSerializer})
    def post(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        ser = CommentInSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        c = asg.add_comment(request.user, s, ser.validated_data["text"], ser.validated_data["anchor"])
        return Response(CommentOutSerializer(c).data, status=status.HTTP_201_CREATED)


class _BulkItem(serializers.Serializer):
    submission = serializers.IntegerField()
    marks = serializers.DecimalField(max_digits=8, decimal_places=2)
    feedback = serializers.CharField(max_length=5000, required=False, allow_blank=True, default="")


@extend_schema(tags=["teacher-assignments"], request=BulkGradeSerializer, responses=Obj("BulkGradeResult"))
@throttled("bulk")
class TeacherAssignmentBulkGradeView(APIView):
    """Grade many submissions of one assignment in one call. Each row succeeds or fails independently; overrides are not allowed in bulk."""

    permission_classes = PERMS

    def post(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        ser = BulkGradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        results, ok = [], 0
        for raw in ser.validated_data["grades"]:
            item = _BulkItem(data=raw)
            if not item.is_valid():
                results.append({"submission": raw.get("submission"), "ok": False, "error": "invalid_row", "details": item.errors})
                continue
            d = item.validated_data
            sub = Submission.objects.filter(pk=d["submission"], assignment=a).first()
            try:
                if not sub:
                    raise NotFound("Submission not found.")
                asg.grade_submission(request.user, sub, marks=d["marks"], feedback=d["feedback"])
                ok += 1
                results.append({"submission": d["submission"], "ok": True})
            except ServiceError as e:
                results.append({"submission": d["submission"], "ok": False, "error": e.code, "message": e.message})
        log_action(request.user, "assignment.bulk_grade", a, graded=ok, failed=len(results) - ok)
        return Response({"graded": ok, "failed": len(results) - ok, "results": results})


@extend_schema(tags=["teacher-assignments"])
class TeacherAssignmentExtensionsView(APIView):
    permission_classes = PERMS

    @extend_schema(responses=ExtensionOutSerializer(many=True))
    def get(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        return Response(ExtensionOutSerializer(AssignmentExtension.objects.filter(assignment=a).order_by("id"), many=True).data)

    @extend_schema(request=ExtensionSerializer, responses={201: ExtensionOutSerializer})
    def post(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        ser = ExtensionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        from apps.accounts.models import User

        learner = User.objects.filter(pk=d["user"], role="student").first()
        if not learner:
            raise ServiceError("That learner is not enrolled.", "not_enrolled", 400)
        ext = asg.grant_extension(request.user, a, learner, d["new_due_at"], d["reason"])
        return Response(ExtensionOutSerializer(ext).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-assignments"], parameters=[OpenApiParameter("latest", bool, description="default true: newest attempt per learner")], responses={200: bytes})
@throttled("bulk")
class TeacherAssignmentZipView(APIView):
    """Bulk ZIP of submitted files (and text/link notes), one folder per learner."""

    permission_classes = PERMS

    def get(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        qs = _submission_qs().filter(assignment=a)
        if request.query_params.get("latest", "true") != "false":
            qs = qs.filter(attempt_no=Subquery(Submission.objects.filter(assignment=a, user=OuterRef("user")).order_by("-attempt_no").values("attempt_no")[:1]))
        subs = list(qs.order_by("user_id", "attempt_no"))
        total = sum(f.size_bytes for s in subs for f in s.files.all())
        if total > MAX_ZIP_BYTES:
            raise ServiceError("The submissions are too large to download in one ZIP. Filter or download individually.", "too_large", 413)
        tmp = tempfile.TemporaryFile()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for s in subs:
                folder = f"{slugify(s.user.name) or 'learner'}_{s.user_id}/attempt{s.attempt_no}"
                note = "\n".join(x for x in (s.text, s.link_url) if x)
                if note:
                    z.writestr(f"{folder}/submission.txt", note)
                for f in s.files.all():
                    try:
                        with f.file.open("rb") as fh:
                            z.writestr(f"{folder}/{f.original_name}", fh.read())
                    except (FileNotFoundError, ValueError):
                        z.writestr(f"{folder}/{f.original_name}.MISSING.txt", "The stored file could not be read.")
        tmp.seek(0)
        log_action(request.user, "assignment.zip_download", a, submissions=len(subs))
        resp = FileResponse(tmp, as_attachment=True, filename=f"assignment-{a.pk}-submissions.zip", content_type="application/zip")
        resp["Cache-Control"] = "private, no-store"
        return resp


@extend_schema(tags=["teacher-assignments"], parameters=[OpenApiParameter("fmt", str, enum=["csv", "xlsx"])], responses={200: bytes})
class TeacherAssignmentGradesExportView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        a = authoring.assignment_for_author(request.user, pk, grade=True)
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        rows = [[s.user.name, s.user.email, s.attempt_no, s.status, s.submitted_at.isoformat(), "yes" if s.is_late else "no", s.raw_marks, s.marks, a.total_marks,
                 s.graded_at.isoformat() if s.graded_at else ""] for s in Submission.objects.filter(assignment=a).select_related("user").order_by("user_id", "attempt_no")]
        log_action(request.user, "assignment.grades_export", a, rows=len(rows))
        return exports.export_response(fmt, ["Learner", "Email", "Attempt", "Status", "Submitted at", "Late", "Raw marks", "Final marks", "Total marks", "Graded at"], rows,
                                       filename=f"assignment-{a.pk}-grades", title="Grades")


@extend_schema(tags=["teacher-assignments"], request=None, responses=Obj("PlagiarismStatus"))
class TeacherSubmissionPlagiarismView(APIView):
    """Reports (and, when a provider adapter is configured, requests) the plagiarism check. Never fabricates a score."""

    permission_classes = PERMS

    def get(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        return Response({"submission": s.pk, "enabled": s.assignment.plagiarism_enabled, "status": s.plagiarism_status or "not_checked", "score": dec(s.plagiarism_score),
                         **plagiarism.provider_status()})

    def post(self, request, pk):
        s = _sub_for_grader(request.user, pk)
        if not s.assignment.plagiarism_enabled:
            raise Conflict("Plagiarism checking is not enabled for this assignment.", "plagiarism_disabled")
        if plagiarism.provider_status()["adapter_available"]:
            from .tasks import check_plagiarism

            Submission.objects.filter(pk=s.pk).update(plagiarism_status="pending")
            check_plagiarism.delay(s.pk)
            return Response({"submission": s.pk, "status": "pending", **plagiarism.provider_status()}, status=status.HTTP_202_ACCEPTED)
        st = plagiarism.check_submission(s.pk)  # records not_configured / unsupported_provider honestly
        return Response({"submission": s.pk, "status": st, "score": None, **plagiarism.provider_status()})
