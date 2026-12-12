"""Teacher/admin-side authoring services: scoped lookups (IDOR -> 404), quiz composition, publish validation, duplication and analytics."""
from django.db import transaction
from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q

from apps.catalog.models import Course
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.common.sanitize import clean_text

from . import quiz as quizsvc
from .access import can_author, can_grade
from .models import Assignment, Attempt, AttemptQuestion, Question, QuestionOption, Quiz, QuizQuestion, QuizRule, RubricCriterion


# ------------------------------------------------------------------ scoped lookups
def course_for_author(user, course_id) -> Course:
    c = Course.objects.filter(pk=course_id, deleted_at__isnull=True).select_related("teacher").first()
    if not c or not can_author(user, c):
        raise NotFound("Course not found.")
    return c


def course_for_grader(user, course_id) -> Course:
    c = Course.objects.filter(pk=course_id, deleted_at__isnull=True).select_related("teacher").first()
    if not c or not (can_author(user, c) or can_grade(user, c)):
        raise NotFound("Course not found.")
    return c


def authored_course_ids(user):
    return Course.objects.filter(Q(teacher=user) | Q(staff__user=user, staff__can_edit_content=True), deleted_at__isnull=True).values("pk")


def questions_for(user):
    """Questions a teacher may see: their own plus those attached to courses they can edit."""
    return Question.objects.filter(Q(owner=user) | Q(course_id__in=authored_course_ids(user)))


def question_for_author(user, pk) -> Question:
    q = Question.objects.select_related("course__teacher").prefetch_related("options").filter(pk=pk).first()
    if not q or not (q.owner_id == user.pk or (q.course_id and can_author(user, q.course))):
        raise NotFound("Question not found.")
    return q


def quiz_for_author(user, pk, *, grade=False) -> Quiz:
    q = Quiz.objects.select_related("course__teacher").filter(pk=pk, course__deleted_at__isnull=True).first()
    if not q or not (can_author(user, q.course) or (grade and can_grade(user, q.course))):
        raise NotFound("Quiz not found.")
    return q


def assignment_for_author(user, pk, *, grade=False) -> Assignment:
    a = Assignment.objects.select_related("course__teacher").filter(pk=pk, course__deleted_at__isnull=True).first()
    if not a or not (can_author(user, a.course) or (grade and can_grade(user, a.course))):
        raise NotFound("Assignment not found.")
    return a


# ------------------------------------------------------------------ questions
def duplicate_question(actor, q: Question) -> Question:
    with transaction.atomic():
        opts = list(q.options.all())
        copy = Question.objects.create(owner=actor, course=q.course, topic=q.topic, difficulty=q.difficulty, type=q.type, text=q.text, marks=q.marks,
                                       negative_marks=q.negative_marks, explanation=q.explanation, hint=q.hint, tags=list(q.tags or []), config=dict(q.config or {}),
                                       moderation="approved")
        QuestionOption.objects.bulk_create([QuestionOption(question=copy, text=o.text, is_correct=o.is_correct, position=o.position, match_text=o.match_text) for o in opts])
        log_action(actor, "question.duplicate", copy, source=q.pk)
    return copy


# ------------------------------------------------------------------ quiz composition
@transaction.atomic
def set_quiz_questions(actor, quiz: Quiz, items: list[dict]) -> list[QuizQuestion]:
    """Replace the fixed question list. items: [{question: id, marks_override?: number}] in display order."""
    ids = [i["question"] for i in items]
    if len(set(ids)) != len(ids):
        raise ServiceError("A question can only be added once.", "duplicate_question", 400)
    found = {q.pk: q for q in Question.objects.filter(quizsvc.question_pool(quiz), pk__in=ids)}
    missing = [i for i in ids if i not in found]
    if missing:
        raise ServiceError("Some questions are not available for this quiz (inactive, removed by moderation or outside the course).", "invalid_questions", 400, {"questions": missing})
    quiz.quiz_questions.all().delete()
    rows = QuizQuestion.objects.bulk_create([QuizQuestion(quiz=quiz, question=found[i["question"]], position=n, marks_override=i.get("marks_override")) for n, i in enumerate(items)])
    log_action(actor, "quiz.questions_set", quiz, count=len(rows))
    return rows


@transaction.atomic
def set_quiz_rules(actor, quiz: Quiz, rules: list[dict]) -> list[QuizRule]:
    quiz.rules.all().delete()
    out = QuizRule.objects.bulk_create([QuizRule(quiz=quiz, difficulty=r.get("difficulty", ""), topic=clean_text(r.get("topic", ""))[:120], tag=clean_text(r.get("tag", ""))[:50],
                                                 count=r["count"], marks_override=r.get("marks_override")) for r in rules])
    log_action(actor, "quiz.rules_set", quiz, count=len(out))
    return out


def publish_problems(quiz: Quiz) -> list[str]:
    problems = []
    fixed = [qq for qq in quiz.quiz_questions.select_related("question") if qq.question.is_active and qq.question.moderation == "approved"]
    rules = list(quiz.rules.all())
    if not fixed and not rules:
        problems.append("Add at least one question or a random-selection rule.")
    else:
        expected = len(fixed) + sum(r.count for r in rules)
        if quizsvc.available_question_count(quiz) < expected:
            problems.append("The question bank does not hold enough matching questions for the random-selection rules.")
    if quiz.answer_visibility == "scheduled" and not quiz.results_release_at:
        problems.append("Set the results release time for scheduled answer visibility.")
    if quiz.starts_at and quiz.ends_at and quiz.ends_at <= quiz.starts_at:
        problems.append("The closing time must be after the opening time.")
    if quiz.kind in ("final_exam", "certification") and quiz.pass_percent <= 0:
        problems.append("A final exam / certification test needs a passing score above 0%.")
    return problems


def publish_quiz(actor, quiz: Quiz) -> Quiz:
    if quiz.is_published:
        return quiz
    problems = publish_problems(quiz)
    if problems:
        raise ServiceError("This quiz cannot be published yet.", "quiz_not_publishable", 400, {"problems": problems})
    quiz.is_published = True
    quiz.save(update_fields=["is_published", "updated_at"])
    log_action(actor, "quiz.publish", quiz)
    return quiz


def unpublish_quiz(actor, quiz: Quiz) -> Quiz:
    if quiz.is_published:
        quiz.is_published = False
        quiz.save(update_fields=["is_published", "updated_at"])
        log_action(actor, "quiz.unpublish", quiz)
    return quiz


@transaction.atomic
def duplicate_quiz(actor, quiz: Quiz) -> Quiz:
    copy = Quiz.objects.create(course=quiz.course, title=f"{quiz.title} (copy)"[:200], instructions=quiz.instructions, kind=quiz.kind, duration_minutes=quiz.duration_minutes,
                               pass_percent=quiz.pass_percent, max_attempts=quiz.max_attempts, shuffle_questions=quiz.shuffle_questions, shuffle_options=quiz.shuffle_options,
                               answer_visibility=quiz.answer_visibility, results_release_at=quiz.results_release_at, starts_at=quiz.starts_at, ends_at=quiz.ends_at,
                               retake_cooldown_minutes=quiz.retake_cooldown_minutes, retake_only_if_failed=quiz.retake_only_if_failed, created_by=actor)
    QuizQuestion.objects.bulk_create([QuizQuestion(quiz=copy, question_id=qq.question_id, position=qq.position, marks_override=qq.marks_override) for qq in quiz.quiz_questions.all()])
    QuizRule.objects.bulk_create([QuizRule(quiz=copy, difficulty=r.difficulty, topic=r.topic, tag=r.tag, count=r.count, marks_override=r.marks_override) for r in quiz.rules.all()])
    log_action(actor, "quiz.duplicate", copy, source=quiz.pk)
    return copy


def delete_quiz(actor, quiz: Quiz):
    if quiz.attempts.exists():
        raise Conflict("This quiz has learner attempts and cannot be deleted. Unpublish it instead.", "has_attempts")
    log_action(actor, "quiz.delete", quiz)
    quiz.delete()


# ------------------------------------------------------------------ rubric
@transaction.atomic
def set_rubric(actor, assignment: Assignment, criteria: list[dict]):
    from .models import RubricScore

    if RubricScore.objects.filter(criterion__assignment=assignment).exists():
        raise Conflict("Graded submissions already use this rubric; it can no longer be changed.", "rubric_locked")
    assignment.rubric.all().delete()
    out = RubricCriterion.objects.bulk_create([RubricCriterion(assignment=assignment, title=clean_text(c["title"])[:200], description=clean_text(c.get("description", ""))[:500],
                                                               max_points=c["max_points"], position=n) for n, c in enumerate(criteria)])
    log_action(actor, "assignment.rubric_set", assignment, criteria=len(out))
    return out


# ------------------------------------------------------------------ analytics
def quiz_analytics(quiz: Quiz) -> dict:
    done = Attempt.objects.filter(quiz=quiz, status="graded")
    agg = done.aggregate(n=Count("id"), learners=Count("user", distinct=True), avg=Avg("percent"), passed=Count("id", filter=Q(passed=True)),
                         avg_time=Avg(ExpressionWrapper(F("submitted_at") - F("started_at"), output_field=DurationField())))
    n = agg["n"] or 0
    buckets = {f"{i}-{i + 19 if i < 80 else 100}": 0 for i in range(0, 100, 20)}
    for pct in done.values_list("percent", flat=True):
        i = min(int(pct // 20) * 20, 80)
        buckets[f"{i}-{i + 19 if i < 80 else 100}"] += 1
    per_q = (AttemptQuestion.objects.filter(attempt__quiz=quiz, attempt__status__in=["graded", "submitted"], question__isnull=False).values("question_id")
             .annotate(shown=Count("id"), answered=Count("answer", filter=~Q(answer__answer=None)), correct=Count("answer", filter=Q(answer__is_correct=True)),
                       avg_marks=Avg("answer__marks_awarded")).order_by("question_id"))
    questions = [{"question": r["question_id"], "shown": r["shown"], "answered": r["answered"], "correct": r["correct"],
                  "correct_rate": round(r["correct"] * 100 / r["shown"], 1) if r["shown"] else None, "avg_marks": str(round(r["avg_marks"], 2)) if r["avg_marks"] is not None else None}
                 for r in per_q]
    return {"attempts_graded": n, "learners": agg["learners"], "average_percent": str(round(agg["avg"], 2)) if agg["avg"] is not None else None,
            "pass_rate": round(agg["passed"] * 100 / n, 1) if n else None, "average_seconds": int(agg["avg_time"].total_seconds()) if agg["avg_time"] else None,
            "distribution": buckets, "pending_manual_grading": Attempt.objects.filter(quiz=quiz, status="submitted").count(),
            "flagged_attempts": Attempt.objects.filter(quiz=quiz).exclude(suspicious_flags=[]).count(), "questions": questions}
