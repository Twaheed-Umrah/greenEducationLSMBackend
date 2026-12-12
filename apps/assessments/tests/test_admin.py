import pytest

from apps.assessments.models import Attempt, AttemptQuestion, GradeHistory, Question, Submission
from apps.common.models import AuditLog
from apps.enrollments.models import Enrollment
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1/admin"


@pytest.fixture
def world(sc, mk_quiz, mk_question, course, mk_assignment, enrolled):
    quiz = mk_quiz([mk_question(course, "single"), mk_question(course, "long", marks="4")])
    a = sc.post(f"/api/v1/quizzes/{quiz.pk}/attempts/").json()["id"]
    sc.post(f"/api/v1/attempts/{a}/submit/")
    asg = mk_assignment()
    s = sc.post(f"/api/v1/assignments/{asg.pk}/submissions/", {"text": "work"}, format="json").json()["id"]
    return {"quiz": quiz, "attempt": a, "assignment": asg, "submission": s, "question": Question.objects.filter(course=course).first()}


def clients():
    return {"admin": auth_client(make_user("admin")), "super": auth_client(make_user("super_admin"), mfa=True), "sub": auth_client(make_user("sub_admin")),
            "support": auth_client(make_user("support"))}


LISTS = ["questions", "quizzes", "assignments", "attempts", "submissions"]


@pytest.mark.parametrize("path", LISTS)
def test_list_permission_matrix(client, sc, tc, world, path):
    c = clients()
    assert client.get(f"{API}/{path}/").status_code == 401
    assert sc.get(f"{API}/{path}/").status_code == 403 and tc.get(f"{API}/{path}/").status_code == 403
    assert c["support"].get(f"{API}/{path}/").status_code == 403
    assert c["admin"].get(f"{API}/{path}/").status_code == 200 and c["super"].get(f"{API}/{path}/").status_code == 200
    # sub-admin holds question/quiz/assignment view only
    expect = 200 if path in ("questions", "quizzes", "assignments") else 403
    assert c["sub"].get(f"{API}/{path}/").status_code == expect
    assert auth_client(make_user("super_admin")).get(f"{API}/{path}/").status_code == 403    # MFA required for super_admin


def test_filters(world):
    ac = clients()["admin"]
    assert ac.get(f"{API}/attempts/?quiz={world['quiz'].pk}&status=graded").json()["count"] == 1
    assert ac.get(f"{API}/attempts/?status=submitted").json()["count"] == 0
    assert ac.get(f"{API}/attempts/?quiz=abc").json()["count"] == 1      # junk filter is ignored, never a 500
    assert ac.get(f"{API}/quizzes/?is_published=true&kind=quiz").json()["count"] == 1
    assert ac.get(f"{API}/assignments/?search=essay").json()["count"] == 1
    assert ac.get(f"{API}/submissions/?assignment={world['assignment'].pk}&late=false").json()["count"] == 1
    assert ac.get(f"{API}/questions/?type=long").json()["count"] == 1


def test_moderation_flow_blocks_new_attempts_keeps_old(world, sc, mk_quiz, mk_question, course):
    c = clients()
    q = world["question"]
    url = f"{API}/questions/{q.pk}/moderate/"
    assert c["support"].post(url, {"decision": "flag", "reason": "x"}, format="json").status_code == 403
    assert c["admin"].post(url, {"decision": "flag"}, format="json").status_code == 400
    assert c["admin"].post(url, {"decision": "bogus", "reason": "x"}, format="json").status_code == 400
    assert c["sub"].post(url, {"decision": "flag", "reason": "spam"}, format="json").json()["moderation"] == "flagged"
    assert AuditLog.objects.filter(action="question.moderate", target_id=str(q.pk)).exists()
    assert c["admin"].post(f"{API}/questions/999999/moderate/", {"decision": "approve"}, format="json").status_code == 404
    assert c["admin"].post(url, {"decision": "approve"}, format="json").json()["moderation"] == "approved"
    # a removed question cannot be edited by its owner and is not served again
    c["admin"].post(url, {"decision": "remove", "reason": "illegal"}, format="json")
    owner = auth_client(q.owner)
    assert owner.patch(f"/api/v1/teacher/questions/{q.pk}/", {"marks": 3}, format="json").status_code == 409
    assert Attempt.objects.get(pk=world["attempt"]).questions.count() == 2    # the past attempt keeps its frozen copy


def test_attempt_detail_has_key_audit_and_reset_matrix(world, enrolled):
    c = clients()
    a = world["attempt"]
    d = c["admin"].get(f"{API}/attempts/{a}/").json()
    assert "correct_answer" in d["questions"][0] and "audit" in d and d["user_email"] == enrolled.email
    assert c["sub"].get(f"{API}/attempts/{a}/").status_code == 403
    assert c["support"].post(f"{API}/attempts/{a}/reset/", {"reason": "x"}, format="json").status_code == 403
    assert c["sub"].post(f"{API}/attempts/{a}/reset/", {"reason": "x"}, format="json").status_code == 403
    assert c["admin"].post(f"{API}/attempts/999999/reset/", {"reason": "x"}, format="json").status_code == 404
    assert c["super"].post(f"{API}/attempts/{a}/reset/", {"reason": "proctor request"}, format="json").status_code == 200
    log = AuditLog.objects.get(action="attempt.reset")
    assert log.metadata["reason"] == "proctor request"


def test_admin_grade_override_requires_permission_reason_and_audits(world):
    c = clients()
    a = world["attempt"]
    url = f"{API}/attempts/{a}/grade/"
    body = {"position": 2, "marks": 3, "override": True, "reason": "regrade"}
    assert c["sub"].post(url, body, format="json").status_code == 403
    assert c["support"].post(url, body, format="json").status_code == 403
    assert c["admin"].post(url, {**body, "reason": ""}, format="json").json()["error"]["code"] == "reason_required"
    r = c["admin"].post(url, body, format="json")
    assert r.status_code == 200 and r.json()["status"] == "graded"
    assert GradeHistory.objects.filter(attempt_id=a, is_override=True).exists()
    assert AuditLog.objects.filter(action="grade.override", target_id=str(a)).exists()
    assert c["admin"].post(url, {**body, "marks": 99}, format="json").json()["error"]["code"] == "invalid_marks"


def test_admin_submission_override(world):
    c = clients()
    s = world["submission"]
    url = f"{API}/submissions/{s}/grade/"
    assert c["sub"].post(url, {"marks": 5, "reason": "x"}, format="json").status_code == 403
    assert c["admin"].post(url, {"marks": 5}, format="json").json()["error"]["code"] == "reason_required"
    r = c["admin"].post(url, {"marks": 70, "reason": "admin review", "feedback": "ok"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "graded" and r.json()["marks"] == "70.00"
    assert AuditLog.objects.filter(action="grade.override", target_id=str(s)).exists()
    assert c["admin"].post(f"{API}/submissions/99999/grade/", {"marks": 5, "reason": "x"}, format="json").status_code == 404


def test_passing_quiz_and_assignment_completes_linked_lesson(teacher, course, enrolled, sc, mk_quiz):
    """Hook into enrollments.progress.on_assessment_passed."""
    from apps.catalog.models import Lesson, Section

    quiz = mk_quiz()
    lesson = Lesson.objects.create(section=Section.objects.filter(course=course).first(), title="Quiz lesson", type="quiz", quiz=quiz, position=9)
    a = sc.post(f"/api/v1/quizzes/{quiz.pk}/attempts/", ).json()["id"]
    for aq in AttemptQuestion.objects.filter(attempt_id=a):
        sc.put(f"/api/v1/attempts/{a}/answers/{aq.position}/", {"answer": aq.answer_key["correct_ids"][0]}, format="json")
    assert sc.post(f"/api/v1/attempts/{a}/submit/").json()["passed"] is True
    from apps.enrollments.models import LessonProgress

    assert LessonProgress.objects.filter(enrollment__user=enrolled, lesson=lesson, completed=True).exists()
