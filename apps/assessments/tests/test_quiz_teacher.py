from datetime import timedelta

import pytest
from django.utils import timezone

from apps.assessments.models import Attempt, AttemptQuestion, GradeHistory, Quiz
from apps.catalog.models import CourseStaff
from apps.common.models import AuditLog
from apps.enrollments import services as enr_services
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"


def base(**kw):
    return {"title": "Midterm", **kw}


def test_create_quiz_roles(client, tc, sc, other_teacher, course):
    url = f"{API}/teacher/courses/{course.pk}/quizzes/"
    assert client.post(url, base(), format="json").status_code == 401
    assert sc.post(url, base(), format="json").status_code == 403
    assert auth_client(other_teacher).post(url, base(), format="json").status_code == 404
    assert auth_client(other_teacher).get(url).status_code == 404
    r = tc.post(url, base(duration_minutes=30, pass_percent=60, max_attempts=2), format="json")
    assert r.status_code == 201 and r.json()["is_published"] is False
    assert AuditLog.objects.filter(action="quiz.create").exists()
    assert tc.get(url).json()["count"] == 1


@pytest.mark.parametrize("bad", [{"title": ""}, {"duration_minutes": 0}, {"pass_percent": 101}, {"max_attempts": 0}, {"kind": "x"}, {"answer_visibility": "scheduled"},
                                 {"starts_at": "2030-01-02T00:00:00Z", "ends_at": "2030-01-01T00:00:00Z"}, {"retake_cooldown_minutes": -1}])
def test_quiz_validation(tc, course, bad):
    assert tc.post(f"{API}/teacher/courses/{course.pk}/quizzes/", base(**bad), format="json").status_code == 400


def test_publish_requires_questions_then_ok_and_idempotent(tc, course, mk_question):
    qid = tc.post(f"{API}/teacher/courses/{course.pk}/quizzes/", base(), format="json").json()["id"]
    r = tc.post(f"{API}/teacher/quizzes/{qid}/actions/publish/")
    assert r.status_code == 400 and r.json()["error"]["code"] == "quiz_not_publishable"
    q = mk_question(course)
    assert tc.put(f"{API}/teacher/quizzes/{qid}/questions/", {"questions": [{"question": q.pk, "marks_override": "5"}]}, format="json").status_code == 200
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/publish/").json()["is_published"] is True
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/publish/").status_code == 200
    assert tc.put(f"{API}/teacher/quizzes/{qid}/questions/", {"questions": []}, format="json").status_code == 409   # published quiz may not become empty
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/bogus/").status_code == 404
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/unpublish/").json()["is_published"] is False


def test_set_questions_rejects_foreign_duplicate_and_removed(tc, other_teacher, course, mk_question, make_course):
    qid = tc.post(f"{API}/teacher/courses/{course.pk}/quizzes/", base(), format="json").json()["id"]
    foreign = mk_question(None, owner=other_teacher)
    removed = mk_question(course, moderation="removed")
    ok = mk_question(course)
    url = f"{API}/teacher/quizzes/{qid}/questions/"
    assert tc.put(url, {"questions": [{"question": foreign.pk}]}, format="json").status_code == 400
    assert tc.put(url, {"questions": [{"question": removed.pk}]}, format="json").status_code == 400
    assert tc.put(url, {"questions": [{"question": ok.pk}, {"question": ok.pk}]}, format="json").status_code == 400
    assert tc.put(url, {"questions": [{"question": ok.pk, "marks_override": "0"}]}, format="json").status_code == 400
    r = tc.put(url, {"questions": [{"question": ok.pk}]}, format="json")
    assert r.status_code == 200 and r.json()[0]["question"]["options"][0]["is_correct"] in (True, False)
    assert auth_client(other_teacher).put(url, {"questions": []}, format="json").status_code == 404


def test_rules_publish_checks_pool_size(tc, course, mk_question):
    qid = tc.post(f"{API}/teacher/courses/{course.pk}/quizzes/", base(), format="json").json()["id"]
    for _ in range(2):
        mk_question(course, difficulty="easy")
    assert tc.put(f"{API}/teacher/quizzes/{qid}/rules/", {"rules": [{"difficulty": "easy", "count": 3}]}, format="json").status_code == 200
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/publish/").status_code == 400    # only 2 easy questions
    tc.put(f"{API}/teacher/quizzes/{qid}/rules/", {"rules": [{"difficulty": "easy", "count": 2}]}, format="json")
    assert tc.post(f"{API}/teacher/quizzes/{qid}/actions/publish/").status_code == 200
    assert tc.put(f"{API}/teacher/quizzes/{qid}/rules/", {"rules": [{"count": 0}]}, format="json").status_code == 400
    assert tc.put(f"{API}/teacher/quizzes/{qid}/rules/", {"rules": [{"difficulty": "easy", "count": 50}]}, format="json").status_code == 409


def test_patch_delete_duplicate(tc, sc, mk_quiz, other_teacher):
    quiz = mk_quiz()
    assert tc.patch(f"{API}/teacher/quizzes/{quiz.pk}/", {"pass_percent": 80, "shuffle_options": True}, format="json").json()["pass_percent"] == 80
    assert tc.patch(f"{API}/teacher/quizzes/{quiz.pk}/", {"pass_percent": 500}, format="json").status_code == 400
    assert auth_client(other_teacher).patch(f"{API}/teacher/quizzes/{quiz.pk}/", {"title": "x"}, format="json").status_code == 404
    dup = tc.post(f"{API}/teacher/quizzes/{quiz.pk}/actions/duplicate/")
    assert dup.status_code == 201 and dup.json()["is_published"] is False and dup.json()["question_count"] == 1
    sc.post(f"{API}/quizzes/{quiz.pk}/attempts/")
    assert tc.delete(f"{API}/teacher/quizzes/{quiz.pk}/").status_code == 409
    assert tc.delete(f"{API}/teacher/quizzes/{dup.json()['id']}/").status_code == 204


def test_assistant_with_edit_rights_can_author_grader_only_cannot(course, mk_quiz):
    quiz = mk_quiz()
    editor, grader = make_user("teacher"), make_user("teacher")
    CourseStaff.objects.create(course=course, user=editor, can_edit_content=True, can_grade=False)
    CourseStaff.objects.create(course=course, user=grader, can_edit_content=False, can_grade=True)
    assert auth_client(editor).patch(f"{API}/teacher/quizzes/{quiz.pk}/", {"title": "ed"}, format="json").status_code == 200
    gc = auth_client(grader)
    assert gc.get(f"{API}/teacher/quizzes/{quiz.pk}/").status_code == 200
    assert gc.patch(f"{API}/teacher/quizzes/{quiz.pk}/", {"title": "no"}, format="json").status_code == 404


def test_manual_grading_flow_override_and_queue(tc, sc, enrolled, mk_quiz, mk_question, course, other_teacher):
    quiz = mk_quiz([mk_question(course, "single"), mk_question(course, "long", marks="10", text="Explain")], answer_visibility="after_submit")
    a = sc.post(f"{API}/quizzes/{quiz.pk}/attempts/").json()["id"]
    aq1 = AttemptQuestion.objects.get(attempt_id=a, position=1)
    sc.put(f"{API}/attempts/{a}/answers/1/", {"answer": aq1.answer_key["correct_ids"][0]}, format="json")
    sc.put(f"{API}/attempts/{a}/answers/2/", {"answer": "my essay"}, format="json")
    b = sc.post(f"{API}/attempts/{a}/submit/").json()
    assert b["status"] == "submitted" and b["pending_manual_grading"] is True and "score" not in b and not b["answers_visible"]
    assert sc.get(f"{API}/attempts/{a}/result/").json()["status"] == "submitted"
    q = tc.get(f"{API}/teacher/grading-queue/").json()
    assert q["count"] == 1 and q["results"][0]["id"] == a
    assert auth_client(other_teacher).get(f"{API}/teacher/grading-queue/").json()["count"] == 0
    oc = auth_client(other_teacher)
    assert oc.get(f"{API}/teacher/attempts/{a}/").status_code == 404
    assert oc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 2, "marks": 5}, format="json").status_code == 404
    assert sc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 2, "marks": 5}, format="json").status_code == 403
    full = tc.get(f"{API}/teacher/attempts/{a}/").json()
    assert "correct_answer" in full["questions"][0]
    g = f"{API}/teacher/attempts/{a}/grade/"
    assert tc.post(g, {"position": 2, "marks": 11}, format="json").status_code == 400
    assert tc.post(g, {"position": 2, "marks": "abc"}, format="json").status_code == 400
    assert tc.post(g, {"position": 9, "marks": 1}, format="json").status_code == 404
    r = tc.post(g, {"position": 2, "marks": "8", "feedback": "<b>good</b>"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "graded" and r.json()["percent"] == "83.33" and r.json()["passed"] is True
    # final marks: changing needs override; auto-graded answers too
    assert tc.post(g, {"position": 2, "marks": 9}, format="json").json()["error"]["code"] == "override_required"
    assert tc.post(g, {"position": 1, "marks": 0}, format="json").json()["error"]["code"] == "override_required"
    assert tc.post(g, {"position": 2, "marks": 9, "override": True}, format="json").json()["error"]["code"] == "reason_required"
    r = tc.post(g, {"position": 2, "marks": 10, "override": True, "reason": "re-read the essay"}, format="json")
    assert r.status_code == 200 and r.json()["percent"] == "100.00"
    assert AuditLog.objects.filter(action="grade.override", target_id=str(a)).count() == 1
    assert GradeHistory.objects.filter(attempt_id=a, is_override=True).count() == 1 and GradeHistory.objects.filter(attempt_id=a).count() == 2
    # learner now sees released answers and feedback
    res = sc.get(f"{API}/attempts/{a}/result/").json()
    assert res["answers_visible"] and res["questions"][1]["feedback"] == "good" and res["questions"][1]["marks_awarded"] == "10.00"
    assert tc.get(f"{API}/teacher/grading-queue/").json()["count"] == 0


def test_teacher_cannot_grade_in_progress_and_assistant_override_rule(tc, sc, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course, "long", marks="4")])
    a = sc.post(f"{API}/quizzes/{quiz.pk}/attempts/").json()["id"]
    assert tc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 1, "marks": 1}, format="json").status_code == 409
    sc.post(f"{API}/attempts/{a}/submit/")
    grader = make_user("teacher")
    CourseStaff.objects.create(course=course, user=grader, can_grade=True)
    gc = auth_client(grader)
    assert gc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 1, "marks": 2}, format="json").status_code == 200
    r = gc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 1, "marks": 3, "override": True, "reason": "x"}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "override_forbidden"      # only the owner / grade.override holders
    assert tc.post(f"{API}/teacher/attempts/{a}/grade/", {"position": 1, "marks": 3, "override": True, "reason": "x"}, format="json").status_code == 200


def test_unanswered_manual_question_auto_zero(tc, sc, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course, "long")])
    a = sc.post(f"{API}/quizzes/{quiz.pk}/attempts/").json()["id"]
    b = sc.post(f"{API}/attempts/{a}/submit/").json()
    assert b["status"] == "graded" and b["score"] == "0.00"


def test_teacher_attempt_reset_and_listing_filters_export_analytics(tc, sc, enrolled, mk_quiz, course, other_teacher):
    quiz = mk_quiz()
    a = sc.post(f"{API}/quizzes/{quiz.pk}/attempts/").json()["id"]
    sc.post(f"{API}/attempts/{a}/events/", {"kind": "copy"}, format="json")
    sc.post(f"{API}/attempts/{a}/submit/")
    base_url = f"{API}/teacher/quizzes/{quiz.pk}/attempts/"
    assert tc.get(base_url).json()["count"] == 1
    assert tc.get(base_url + "?flagged=true").json()["count"] == 1 and tc.get(base_url + "?status=in_progress").json()["count"] == 0
    assert tc.get(base_url + f"?q={enrolled.email[:5]}").json()["count"] == 1
    assert auth_client(other_teacher).get(base_url).status_code == 404
    assert b"Learner" in tc.get(base_url + "export/").content and tc.get(base_url + "export/?fmt=zip").status_code == 400
    an = tc.get(f"{API}/teacher/quizzes/{quiz.pk}/analytics/").json()
    assert an["attempts_graded"] == 1 and an["pass_rate"] == 0.0 or an["attempts_graded"] == 1
    assert an["questions"][0]["shown"] == 1 and an["flagged_attempts"] == 1
    assert tc.post(f"{API}/teacher/attempts/{a}/reset/", {"reason": "tech issue"}, format="json").status_code == 200
    assert Attempt.objects.get(pk=a).status == "reset"
    assert AuditLog.objects.filter(action="attempt.reset").exists()
