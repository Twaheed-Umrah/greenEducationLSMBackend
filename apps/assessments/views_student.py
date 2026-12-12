"""Learner-facing quizzes and assignments. Every object is resolved through the learner's own live enrollment (anything else is a 404)."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Avg, Max, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import Conflict, NotFound
from apps.common.permissions import IsStudent
from apps.common.throttling import throttled
from apps.common.uploads import signed_media_url
from apps.enrollments.models import Enrollment
from apps.enrollments.services import LIVE

from . import assignments as asg
from . import quiz as quizsvc
from .models import Assignment, AssignmentExtension, Attempt, Quiz, Submission, SubmissionComment
from .serializers import (AnswerSerializer, AttachmentSerializer, CommentInSerializer, CommentOutSerializer, EventSerializer, RubricSerializer, SubmissionEditSerializer,
                          SubmissionInputSerializer, dec, passthrough, submission_dict)

PERMS = [IsAuthenticated, IsStudent]


class WriteThrottleMixin:
    """The scope applies to writes only; reading history is not rate-limited by the write scope."""

    def get_throttles(self):
        return super().get_throttles() if self.request.method not in ("GET", "HEAD", "OPTIONS") else []

MIN_COHORT = 5  # cohort statistics are withheld below this many learners (no de-anonymisation of small classes)


def _client_ip(request):
    return request.META.get("REMOTE_ADDR")


def _enrolled_course_ids(user):
    now = timezone.now()
    return Enrollment.objects.filter(user=user, status__in=LIVE).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).values("course_id")


# ================================================================== quizzes
def quiz_dict(quiz: Quiz, attempts: list, *, detail=False) -> dict:
    now = timezone.now()
    counted = [a for a in attempts if a.status != "reset"]
    graded = [a for a in counted if a.status == "graded"]
    open_ = next((a for a in attempts if a.status == "in_progress"), None)
    blocker = None if open_ else quizsvc.start_blocker(quiz, attempts, now)
    best = max((a.percent for a in graded), default=None)
    out = {"id": quiz.pk, "course": quiz.course_id, "course_title": quiz.course.title, "title": quiz.title, "kind": quiz.kind, "duration_minutes": quiz.duration_minutes,
           "question_count": len(quiz.quiz_questions.all()) + sum(r.count for r in quiz.rules.all()), "pass_percent": quiz.pass_percent, "max_attempts": quiz.max_attempts,
           "attempts_used": len(counted), "attempts_left": None if quiz.max_attempts is None else max(0, quiz.max_attempts - len(counted)), "best_percent": str(best) if best is not None else None,
           "passed": any(a.passed for a in graded), "open_attempt": open_.pk if open_ else None, "starts_at": quiz.starts_at, "ends_at": quiz.ends_at,
           "can_start": open_ is None and blocker is None, "blocked_reason": {"code": blocker[0], "message": blocker[1], **(blocker[2] or {})} if blocker else None,
           "answer_visibility": quiz.answer_visibility, "results_release_at": quiz.results_release_at}
    if detail:
        out.update({"instructions": quiz.instructions, "shuffle_questions": quiz.shuffle_questions, "retake_cooldown_minutes": quiz.retake_cooldown_minutes,
                    "retake_only_if_failed": quiz.retake_only_if_failed, "attempts": [quizsvc.attempt_summary(a) for a in sorted(attempts, key=lambda a: a.number)]})
    return out


def _my_quiz(user, pk) -> Quiz:
    qs = Quiz.objects.filter(is_published=True, course__deleted_at__isnull=True, course_id__in=_enrolled_course_ids(user)).select_related("course")
    return get_object_or_404(qs.prefetch_related("quiz_questions", "rules", Prefetch("attempts", queryset=Attempt.objects.filter(user=user).order_by("number"), to_attr="mine")), pk=pk)


@extend_schema(tags=["quizzes"], responses=passthrough("QuizStudent")(many=True),
               parameters=[OpenApiParameter("course", int, description="Only quizzes of this course"), OpenApiParameter("kind", str, description="quiz | final_exam | certification")])
class QuizListView(generics.ListAPIView):
    permission_classes = PERMS
    serializer_class = passthrough("QuizStudent")
    filterset_fields = ["course", "kind"]
    ordering_fields = ["created_at", "ends_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        u = self.request.user
        return (Quiz.objects.filter(is_published=True, course__deleted_at__isnull=True, course_id__in=_enrolled_course_ids(u)).select_related("course")
                .prefetch_related("quiz_questions", "rules", Prefetch("attempts", queryset=Attempt.objects.filter(user=u).order_by("number"), to_attr="mine")))

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        return self.get_paginated_response([quiz_dict(q, q.mine) for q in page])


@extend_schema(tags=["quizzes"], responses=passthrough("QuizStudentDetail"))
class QuizDetailView(APIView):
    """Instructions, limits and the learner's history. Never includes questions or answers."""

    permission_classes = PERMS

    def get(self, request, pk):
        q = _my_quiz(request.user, pk)
        return Response(quiz_dict(q, q.mine, detail=True))


@extend_schema(tags=["quizzes"])
@throttled("quiz_attempt")
class QuizAttemptsView(WriteThrottleMixin, APIView):
    permission_classes = PERMS

    @extend_schema(responses=passthrough("AttemptHistory")(many=True))
    def get(self, request, pk):
        q = _my_quiz(request.user, pk)
        return Response([quizsvc.attempt_summary(a) for a in reversed(q.mine)])

    @extend_schema(request=None, responses={200: passthrough("AttemptStarted"), 201: passthrough("AttemptStarted")})
    def post(self, request, pk):
        quiz = Quiz.objects.filter(pk=pk).first()
        if not quiz:
            raise NotFound("Quiz not found.")
        a, created = quizsvc.start_attempt(request.user, quiz, ip=_client_ip(request), ua=request.META.get("HTTP_USER_AGENT", ""))
        a = Attempt.objects.select_related("quiz__course").get(pk=a.pk)
        return Response(quizsvc.attempt_payload(a, viewer=request.user), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@extend_schema(tags=["quizzes"], responses=passthrough("ScoreComparison"))
class QuizCompareView(APIView):
    """The learner's attempts against the cohort (best score per learner). Cohort figures need at least MIN_COHORT learners."""

    permission_classes = PERMS

    def get(self, request, pk):
        q = _my_quiz(request.user, pk)
        mine = [a for a in q.mine if a.status == "graded"]
        best_mine = max((a.percent for a in mine), default=None)
        cohort = list(Attempt.objects.filter(quiz=q, status="graded").values("user").annotate(best=Max("percent")).values_list("best", flat=True))
        out = {"quiz": q.pk, "attempts": [{"number": a.number, "percent": str(a.percent), "passed": a.passed, "submitted_at": a.submitted_at} for a in mine],
               "best_percent": str(best_mine) if best_mine is not None else None,
               "latest_percent": str(mine[-1].percent) if mine else None, "improvement": str(mine[-1].percent - mine[0].percent) if len(mine) > 1 else None, "cohort_size": len(cohort), "cohort_average_percent": None, "percentile": None}
        if len(cohort) >= MIN_COHORT and best_mine is not None:
            out["cohort_average_percent"] = str((sum(cohort, Decimal("0")) / len(cohort)).quantize(Decimal("0.01")))
            out["percentile"] = round(sum(1 for c in cohort if c < best_mine) * 100 / len(cohort), 1)
        return Response(out)


@extend_schema(tags=["quizzes"], responses=passthrough("AttemptState"))
class AttemptDetailView(APIView):
    """In progress: the questions as served (no answers) with the remaining time. Finished: the result; answers appear only once released."""

    permission_classes = PERMS

    def get(self, request, pk):
        a = quizsvc.get_own_attempt(request.user, pk)
        return Response(quizsvc.attempt_payload(a, viewer=request.user))


@extend_schema(tags=["quizzes"], request=AnswerSerializer, responses=passthrough("AnswerSaved"))
@throttled("quiz_answer")
class AttemptAnswerView(APIView):
    """Save progress for one question and/or toggle mark-for-review. `answer: null` clears the answer."""

    permission_classes = PERMS

    def put(self, request, pk, position):
        ser = AnswerSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        ans = quizsvc.save_answer(request.user, pk, position, d["answer"] if "answer" in d else quizsvc.UNSET, marked=d.get("marked_for_review"), ip=_client_ip(request))
        return Response({"position": position, "answer": ans.answer, "marked_for_review": ans.marked_for_review, "saved_at": ans.updated_at})


@extend_schema(tags=["quizzes"], responses=passthrough("Palette"))
class AttemptPaletteView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        a = quizsvc.get_own_attempt(request.user, pk)
        pal = quizsvc.palette(a)
        return Response({"attempt": a.pk, "status": a.status, "palette": pal, "answered": sum(p["answered"] for p in pal), "marked_for_review": sum(p["marked_for_review"] for p in pal),
                         "total": len(pal)})


@extend_schema(tags=["quizzes"], request=EventSerializer, responses={204: None})
@throttled("quiz_answer")
class AttemptEventView(APIView):
    """Client-detected integrity signals (tab switch, copy/paste...). They are recorded as flags for the teacher; they never fail the attempt."""

    permission_classes = PERMS

    def post(self, request, pk):
        ser = EventSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        quizsvc.record_event(request.user, pk, ser.validated_data["kind"])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["quizzes"], request=None, responses=passthrough("AttemptState"))
class AttemptSubmitView(APIView):
    """Idempotent: submitting an already submitted attempt returns its current state."""

    permission_classes = PERMS

    def post(self, request, pk):
        a = quizsvc.submit_attempt(request.user, pk)
        a = Attempt.objects.select_related("quiz__course").get(pk=a.pk)
        return Response(quizsvc.attempt_payload(a, viewer=request.user))


@extend_schema(tags=["quizzes"], responses=passthrough("AttemptState"))
class AttemptResultView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        a = quizsvc.get_own_attempt(request.user, pk)
        if a.status == "in_progress":
            raise Conflict("This attempt is still in progress.", "attempt_in_progress")
        return Response(quizsvc.attempt_payload(a, viewer=request.user))


# ================================================================== assignments
def _status(a: Assignment, subs: list, due, now) -> str:
    if not subs:
        return "overdue" if due and now > due else "pending"
    return {"resubmit_requested": "resubmit_requested", "graded": "graded", "late": "late"}.get(subs[-1].status, "submitted")


def assignment_dict(a: Assignment, subs: list, ext, *, user, detail=False) -> dict:
    now = timezone.now()
    due = ext.new_due_at if ext else a.due_at
    ok, code, late, _ = asg.submission_gate(a, subs, due, now)
    last = subs[-1] if subs else None
    out = {"id": a.pk, "course": a.course_id, "course_title": a.course.title, "title": a.title, "due_at": due, "original_due_at": a.due_at, "extended": bool(ext),
           "total_marks": dec(a.total_marks), "pass_marks": dec(a.pass_marks), "late_policy": a.late_policy, "late_penalty_percent": a.late_penalty_percent, "status": _status(a, subs, due, now),
           "can_submit": ok, "submit_blocked_reason": code, "will_be_late": late, "marks": dec(last.marks) if last and last.status == "graded" else None,
           "attempts_used": len(subs), "allow_resubmission": a.allow_resubmission}
    if detail:
        can_edit = bool(last and last.status == "submitted" and (due is None or now <= due))
        out.update({"instructions": a.instructions, "allowed_extensions": a.allowed_extensions, "max_file_mb": a.max_file_mb, "allow_text": a.allow_text, "allow_link": a.allow_link,
                    "allow_files": a.allow_files, "max_resubmissions": a.max_resubmissions, "attachments": AttachmentSerializer(a.attachments.all(), many=True, context={"viewer": user}).data,
                    "rubric": RubricSerializer(a.rubric.all(), many=True).data, "can_edit_latest": can_edit,
                    "submissions": [submission_dict(s, viewer=user, show_plagiarism=True) for s in reversed(subs)]})
    return out


def _assignment_qs(user):
    return (Assignment.objects.filter(is_published=True, course__deleted_at__isnull=True, course_id__in=_enrolled_course_ids(user)).select_related("course")
            .prefetch_related(Prefetch("submissions", queryset=Submission.objects.filter(user=user).order_by("attempt_no"), to_attr="mine"),
                              Prefetch("extensions", queryset=AssignmentExtension.objects.filter(user=user), to_attr="my_ext")))


@extend_schema(tags=["assignments"], responses=passthrough("AssignmentStudent")(many=True),
               parameters=[OpenApiParameter("course", int), OpenApiParameter("status", str, description="pending | overdue | submitted | late | graded | resubmit_requested")])
class AssignmentListView(generics.ListAPIView):
    permission_classes = PERMS
    serializer_class = passthrough("AssignmentStudent")
    ordering_fields = ["due_at", "created_at"]
    ordering = ["due_at", "-created_at"]
    filterset_fields = ["course"]

    def get_queryset(self):
        return _assignment_qs(self.request.user)

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        want = request.query_params.get("status")
        if want:  # status is derived from the learner's submissions, so it is filtered after loading (bounded by the learner's enrolled courses)
            rows = [a for a in qs if assignment_dict(a, a.mine, a.my_ext[0] if a.my_ext else None, user=request.user)["status"] == want]
            page = self.paginate_queryset(rows)
        else:
            page = self.paginate_queryset(qs)
        return self.get_paginated_response([assignment_dict(a, a.mine, a.my_ext[0] if a.my_ext else None, user=request.user) for a in page])


def _my_assignment(user, pk) -> Assignment:
    return get_object_or_404(_assignment_qs(user), pk=pk)


@extend_schema(tags=["assignments"], responses=passthrough("AssignmentStudentDetail"))
class AssignmentDetailView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        a = _my_assignment(request.user, pk)
        return Response(assignment_dict(a, a.mine, a.my_ext[0] if a.my_ext else None, user=request.user, detail=True))


@extend_schema(tags=["assignments"])
@throttled("assignment_submit")
class AssignmentSubmissionsView(WriteThrottleMixin, APIView):
    permission_classes = PERMS
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(responses=passthrough("SubmissionStudent")(many=True))
    def get(self, request, pk):
        a = _my_assignment(request.user, pk)
        return Response([submission_dict(s, viewer=request.user, show_plagiarism=True) for s in reversed(a.mine)])

    @extend_schema(request={"multipart/form-data": SubmissionInputSerializer, "application/json": SubmissionInputSerializer}, responses={201: passthrough("SubmissionStudent")})
    def post(self, request, pk):
        a = _my_assignment(request.user, pk)
        ser = SubmissionInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        s = asg.submit(request.user, a, text=d["text"], link=d["link"], files=d["files"])
        s = Submission.objects.select_related("assignment").prefetch_related("files", "rubric_scores").get(pk=s.pk)
        return Response(submission_dict(s, viewer=request.user, show_plagiarism=True), status=status.HTTP_201_CREATED)


@extend_schema(tags=["assignments"], request={"multipart/form-data": SubmissionEditSerializer, "application/json": SubmissionEditSerializer}, responses=passthrough("SubmissionStudent"))
@throttled("assignment_submit")
class SubmissionEditView(APIView):
    """Amend the latest submission before the deadline and before it is graded."""

    permission_classes = PERMS
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ["patch", "options"]

    def patch(self, request, pk, submission_id):
        _my_assignment(request.user, pk)
        ser = SubmissionEditSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        s = asg.edit_submission(request.user, get_object_or_404(Submission, pk=submission_id, assignment_id=pk, user=request.user).pk, text=d.get("text"), link=d.get("link"),
                                files=d.get("files", []), remove_file_ids=d.get("remove_files", []))
        s = Submission.objects.select_related("assignment").prefetch_related("files", "rubric_scores").get(pk=s.pk)
        return Response(submission_dict(s, viewer=request.user, show_plagiarism=True))


@extend_schema(tags=["assignments"])
class SubmissionCommentsView(APIView):
    permission_classes = PERMS

    def _sub(self, request, submission_id):
        s = Submission.objects.select_related("assignment__course").filter(pk=submission_id, user=request.user).first()
        if not s:
            raise NotFound("Submission not found.")
        return s

    @extend_schema(responses=CommentOutSerializer(many=True))
    def get(self, request, submission_id):
        s = self._sub(request, submission_id)
        return Response(CommentOutSerializer(SubmissionComment.objects.filter(submission=s).select_related("author").order_by("created_at", "id"), many=True).data)

    @extend_schema(request=CommentInSerializer, responses={201: CommentOutSerializer})
    def post(self, request, submission_id):
        s = self._sub(request, submission_id)
        ser = CommentInSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        c = asg.add_comment(request.user, s, ser.validated_data["text"], ser.validated_data["anchor"])
        return Response(CommentOutSerializer(c).data, status=status.HTTP_201_CREATED)
