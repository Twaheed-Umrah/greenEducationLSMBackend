from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.assessments import authoring
from apps.assessments.models import Assignment, Question, QuestionOption, Quiz, QuizQuestion
from apps.enrollments import services as enr_services
from conftest import auth_client, make_user


@pytest.fixture
def course(teacher, make_course):
    return make_course(teacher)


@pytest.fixture
def enrolled(course):
    u = make_user("student")
    enr_services.enroll(u, course, "free")
    return u


@pytest.fixture
def other_teacher():
    return make_user("teacher")


@pytest.fixture
def mk_question(teacher):
    def _mk(course=None, qtype="single", correct=1, marks="2", negative="0", text="Pick the right one", owner=None, **kw):
        q = Question.objects.create(owner=owner or teacher, course=course, type=qtype, text=text, marks=Decimal(marks), negative_marks=Decimal(negative), explanation="Because.", **kw)
        if qtype in ("single", "multiple", "true_false"):
            opts = [("A", correct == 0), ("B", correct == 1), ("C", False)] if qtype == "single" else [("A", True), ("B", True), ("C", False)]
            if qtype == "true_false":
                opts = [("True", True), ("False", False)]
            for i, (t, ok) in enumerate(opts):
                QuestionOption.objects.create(question=q, text=t, is_correct=ok, position=i)
        elif qtype == "fill_blank":
            q.config = {"answers": [["paris", "Paris"]]}
            q.save()
        elif qtype == "short":
            q.config = {"accepted": ["42"]}
            q.save()
        elif qtype == "ordering":
            for i, t in enumerate(["first", "second", "third"]):
                QuestionOption.objects.create(question=q, text=t, position=i)
        elif qtype == "matching":
            for i, (l, r) in enumerate([("a", "1"), ("b", "2")]):
                QuestionOption.objects.create(question=q, text=l, match_text=r, position=i)
        return q
    return _mk


@pytest.fixture
def mk_quiz(teacher, course, mk_question):
    def _mk(questions=None, published=True, **kw):
        quiz = Quiz.objects.create(course=course, title="Quiz 1", created_by=teacher, pass_percent=kw.pop("pass_percent", 50), **kw)
        qs = questions if questions is not None else [mk_question(course)]
        for i, q in enumerate(qs):
            QuizQuestion.objects.create(quiz=quiz, question=q, position=i)
        if published:
            quiz.is_published = True
            quiz.save()
        return quiz
    return _mk


@pytest.fixture
def mk_assignment(teacher, course):
    def _mk(published=True, **kw):
        kw.setdefault("title", "Essay")
        kw.setdefault("total_marks", Decimal("100"))
        return Assignment.objects.create(course=course, created_by=teacher, is_published=published, **kw)
    return _mk


@pytest.fixture
def tc(teacher):
    return auth_client(teacher)


@pytest.fixture
def sc(enrolled):
    return auth_client(enrolled)


def correct_answer(client, attempt):
    """Look up the right answer from the DB (tests only)."""
    from apps.assessments.models import AttemptQuestion

    out = {}
    for aq in AttemptQuestion.objects.filter(attempt_id=attempt):
        k = aq.answer_key
        out[aq.position] = k.get("correct_ids", [None])[0] if aq.type == "single" else k
    return out
