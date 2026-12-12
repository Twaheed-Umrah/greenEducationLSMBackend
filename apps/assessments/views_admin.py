"""Assessment oversight: global question bank, quizzes, assignments, attempt logs, resets, grade overrides. Gated by granular RBAC codes."""
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.exceptions import NotFound
from apps.common.permissions import require
from apps.common.throttling import throttled

from . import assignments as asg
from . import quiz as quizsvc
from .models import Assignment, Attempt, Question, Quiz, Submission
from .serializers import (AttemptGradeSerializer, ModerationSerializer, QuestionSerializer, QuizTeacherSerializer, AssessmentReasonSerializer, SubmissionGradeSerializer,
                          AssignmentTeacherSerializer, passthrough, submission_dict)
from .views_teacher import QUESTION_PARAMS, _filtered_questions, _grade_kwargs, attempt_row, filter_attempts, ATTEMPT_PARAMS

Obj = passthrough


def _perm(code):
    return [IsAuthenticated, require(code)]


@extend_schema(tags=["admin-assessments"], parameters=[*QUESTION_PARAMS, OpenApiParameter("owner", int)], responses=QuestionSerializer(many=True))
class AdminQuestionListView(generics.ListAPIView):
    permission_classes = _perm("question.view")
    serializer_class = QuestionSerializer
    ordering = ["-created_at"]

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "viewer": self.request.user}

    def get_queryset(self):
        qs = Question.objects.select_related("owner").prefetch_related("options")
        if self.request.query_params.get("owner", "").isdigit():
            qs = qs.filter(owner_id=self.request.query_params["owner"])
        return _filtered_questions(self.request, qs)


@extend_schema(tags=["admin-assessments"], request=ModerationSerializer, responses=QuestionSerializer)
@throttled("admin_sensitive")
class AdminQuestionModerateView(APIView):
    """approve | flag | remove. Flagged/removed questions are no longer drawn into new attempts (past attempts keep their frozen copy)."""

    permission_classes = _perm("question.moderate")

    def post(self, request, pk):
        q = get_object_or_404(Question.objects.select_related("owner").prefetch_related("options"), pk=pk)
        ser = ModerationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        before = q.moderation
        q.moderation = {"approve": "approved", "flag": "flagged", "remove": "removed"}[d["decision"]]
        q.save(update_fields=["moderation", "updated_at"])
        log_action(request.user, "question.moderate", q, decision=d["decision"], before=before, reason=d["reason"], owner=q.owner_id)
        return Response(QuestionSerializer(q, context={"viewer": request.user}).data)


@extend_schema(tags=["admin-assessments"], responses=QuizTeacherSerializer(many=True), parameters=[OpenApiParameter("course", int), OpenApiParameter("teacher", int)])
class AdminQuizListView(generics.ListAPIView):
    permission_classes = _perm("quiz.view")
    serializer_class = QuizTeacherSerializer
    filterset_fields = ["course", "kind", "is_published", "answer_visibility"]
    search_fields = ["title", "course__title"]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = Quiz.objects.select_related("course").prefetch_related("quiz_questions", "rules")
        t = self.request.query_params.get("teacher", "")
        return qs.filter(course__teacher_id=t) if t.isdigit() else qs


@extend_schema(tags=["admin-assessments"], responses=AssignmentTeacherSerializer(many=True))
class AdminAssignmentListView(generics.ListAPIView):
    permission_classes = _perm("assignment.view")
    serializer_class = AssignmentTeacherSerializer
    filterset_fields = ["course", "is_published", "late_policy"]
    search_fields = ["title", "course__title"]
    ordering = ["-created_at"]

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "viewer": self.request.user}

    def get_queryset(self):
        return Assignment.objects.select_related("course").prefetch_related("attachments", "rubric").annotate(submission_count=Count("submissions", distinct=True))


@extend_schema(tags=["admin-assessments"], parameters=[*ATTEMPT_PARAMS, OpenApiParameter("quiz", int), OpenApiParameter("course", int)], responses=Obj("AttemptRow")(many=True))
class AdminAttemptListView(generics.ListAPIView):
    """Attempt logs. flagged=true lists attempts with suspicious-activity flags."""

    permission_classes = _perm("attempt.view")
    serializer_class = Obj("AttemptRow")
    ordering_fields = ["started_at", "percent"]
    ordering = ["-started_at"]

    def get_queryset(self):
        qs = Attempt.objects.select_related("user", "quiz")
        p = self.request.query_params
        if p.get("quiz", "").isdigit():
            qs = qs.filter(quiz_id=p["quiz"])
        if p.get("course", "").isdigit():
            qs = qs.filter(quiz__course_id=p["course"])
        return filter_attempts(self.request, qs)

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        return self.get_paginated_response([attempt_row(a) for a in page])


def _attempt(pk) -> Attempt:
    a = Attempt.objects.select_related("quiz__course__teacher", "user").filter(pk=pk).first()
    if not a:
        raise NotFound("Attempt not found.")
    return a


@extend_schema(tags=["admin-assessments"], responses=Obj("AttemptFull"))
class AdminAttemptDetailView(APIView):
    permission_classes = _perm("attempt.view")

    def get(self, request, pk):
        a = _attempt(pk)
        from apps.common.models import AuditLog

        history = [{"action": x.action, "actor": x.actor_email, "at": x.created_at, "metadata": x.metadata} for x in AuditLog.objects.filter(target_type="Attempt", target_id=str(a.pk))[:50]]
        grades = [{"old": g.old_marks, "new": g.new_marks, "by": g.changed_by_id, "reason": g.reason, "override": g.is_override, "at": g.created_at} for g in a.grade_history.all()]
        return Response({**attempt_row(a), **quizsvc.attempt_payload(a, staff=True, viewer=request.user), "audit": history, "grade_history": grades})


@extend_schema(tags=["admin-assessments"], request=AssessmentReasonSerializer, responses=Obj("AttemptRow"))
@throttled("admin_sensitive")
class AdminAttemptResetView(APIView):
    permission_classes = _perm("attempt.reset")

    def post(self, request, pk):
        a = _attempt(pk)
        ser = AssessmentReasonSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(attempt_row(quizsvc.reset_attempt(request.user, a, ser.validated_data["reason"])))


@extend_schema(tags=["admin-assessments"], request=AttemptGradeSerializer, responses=Obj("AttemptFull"))
@throttled("admin_sensitive")
class AdminAttemptGradeOverrideView(APIView):
    """Changes a single answer's marks. Always an override: reason required, written to grade history and the audit log."""

    permission_classes = _perm("grade.override")

    def post(self, request, pk):
        a = _attempt(pk)
        ser = AttemptGradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        a = quizsvc.grade_answer_manually(request.user, a, d["position"], d["marks"], d["feedback"], override=True, reason=d["reason"])
        return Response({**attempt_row(a), **quizsvc.attempt_payload(a, staff=True, viewer=request.user)})


@extend_schema(tags=["admin-assessments"], parameters=[OpenApiParameter("assignment", int), OpenApiParameter("status", str), OpenApiParameter("late", bool), OpenApiParameter("q", str)],
               responses=Obj("SubmissionRow")(many=True))
class AdminSubmissionListView(generics.ListAPIView):
    permission_classes = _perm("submission.view")
    serializer_class = Obj("SubmissionRow")
    ordering = ["-submitted_at"]

    def get_queryset(self):
        qs = Submission.objects.select_related("assignment__course", "user", "graded_by").prefetch_related("files", "rubric_scores")
        p = self.request.query_params
        if p.get("assignment", "").isdigit():
            qs = qs.filter(assignment_id=p["assignment"])
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("late") in ("true", "false"):
            qs = qs.filter(is_late=p["late"] == "true")
        if p.get("q"):
            qs = qs.filter(Q(user__email__icontains=p["q"]) | Q(user__name__icontains=p["q"]))
        return qs

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        return self.get_paginated_response([submission_dict(s, viewer=request.user, grader=True) for s in page])


@extend_schema(tags=["admin-assessments"], request=SubmissionGradeSerializer, responses=Obj("SubmissionRow"))
@throttled("admin_sensitive")
class AdminSubmissionGradeOverrideView(APIView):
    permission_classes = _perm("grade.override")

    def post(self, request, pk):
        s = get_object_or_404(Submission, pk=pk)
        ser = SubmissionGradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        kw = {**_grade_kwargs(ser.validated_data), "override": True}
        asg.grade_submission(request.user, s, **kw)
        s = Submission.objects.select_related("assignment__course", "user", "graded_by").prefetch_related("files", "rubric_scores").get(pk=pk)
        return Response(submission_dict(s, viewer=request.user, grader=True))
