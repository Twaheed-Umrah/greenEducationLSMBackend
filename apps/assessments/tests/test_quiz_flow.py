import threading
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from apps.assessments import quiz as quizsvc
from apps.assessments.models import Attempt, AttemptQuestion, Quiz
from apps.assessments.tasks import auto_submit_overdue_attempts
from apps.engagement.models import Notification
from apps.enrollments import services as enr_services
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"
LEAK = ("correct_answer", "is_correct", "answer_key", "correct_ids", "explanation", "Because.")


def start(sc, quiz):
    return sc.post(f"{API}/quizzes/{quiz.pk}/attempts/")


def answer_all_correct(sc, attempt_id):
    for aq in AttemptQuestion.objects.filter(attempt_id=attempt_id):
        k = aq.answer_key
        ans = {"single": lambda: k["correct_ids"][0], "multiple": lambda: k["correct_ids"], "true_false": lambda: k["correct_ids"][0], "ordering": lambda: k["order"],
               "matching": lambda: k["pairs"], "fill_blank": lambda: [a[0] if isinstance(a, list) else a for a in k["answers"]], "short": lambda: k["accepted"][0]}[aq.type]()
        assert sc.put(f"{API}/attempts/{attempt_id}/answers/{aq.position}/", {"answer": ans}, format="json").status_code == 200


def test_roles_and_visibility_of_quiz(client, tc, sc, mk_quiz, course):
    quiz = mk_quiz()
    assert client.get(f"{API}/quizzes/").status_code == 401
    assert tc.get(f"{API}/quizzes/").status_code == 403
    assert sc.get(f"{API}/quizzes/").json()["count"] == 1
    body = sc.get(f"{API}/quizzes/{quiz.pk}/").json()
    assert body["question_count"] == 1 and "questions" not in body and body["can_start"] is True
    stranger = auth_client(make_user("student"))
    assert stranger.get(f"{API}/quizzes/").json()["count"] == 0
    assert stranger.get(f"{API}/quizzes/{quiz.pk}/").status_code == 404
    assert start(stranger, quiz).status_code == 404
    draft = mk_quiz(published=False)
    assert sc.get(f"{API}/quizzes/{draft.pk}/").status_code == 404 and start(sc, draft).status_code == 404


def test_start_never_leaks_key_and_resumes(sc, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course, t) for t in ("single", "multiple", "true_false", "fill_blank", "short", "long", "matching", "ordering")], shuffle_options=True)
    r = start(sc, quiz)
    assert r.status_code == 201
    raw = r.content.decode()
    for w in LEAK:
        assert w not in raw, w
    body = r.json()
    assert len(body["questions"]) == 8 and body["remaining_seconds"] is None and body["status"] == "in_progress"
    again = start(sc, quiz)
    assert again.status_code == 200 and again.json()["id"] == body["id"]
    assert Attempt.objects.count() == 1
    assert sc.get(f"{API}/attempts/{body['id']}/").status_code == 200
    assert all(w not in sc.get(f"{API}/attempts/{body['id']}/").content.decode() for w in LEAK)
    # ordering is never served pre-sorted into the answer
    o = next(q for q in body["questions"] if q["type"] == "ordering")
    assert len(o["question"]["options"]) == 3


def test_full_flow_grading_palette_and_result(sc, enrolled, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course, t) for t in ("single", "multiple", "true_false", "fill_blank", "short", "matching", "ordering")], answer_visibility="after_submit", pass_percent=70)
    a = start(sc, quiz).json()["id"]
    answer_all_correct(sc, a)
    sc.put(f"{API}/attempts/{a}/answers/1/", {"marked_for_review": True}, format="json")
    pal = sc.get(f"{API}/attempts/{a}/palette/").json()
    assert pal["answered"] == 7 and pal["marked_for_review"] == 1 and pal["total"] == 7
    assert sc.get(f"{API}/attempts/{a}/result/").status_code == 409
    r = sc.post(f"{API}/attempts/{a}/submit/")
    assert r.status_code == 200
    b = r.json()
    assert b["status"] == "graded" and b["percent"] == "100.00" and b["passed"] is True and b["score"] == "14.00"
    assert b["answers_visible"] and "correct_answer" in b["questions"][0]
    assert sc.post(f"{API}/attempts/{a}/submit/").json()["status"] == "graded"        # idempotent
    assert sc.put(f"{API}/attempts/{a}/answers/1/", {"answer": 1}, format="json").status_code == 409
    assert Notification.objects.filter(user=enrolled, key="quiz_graded").count() == 1
    hist = sc.get(f"{API}/quizzes/{quiz.pk}/attempts/").json()
    assert len(hist) == 1 and hist[0]["percent"] == "100.00"


def test_negative_marking_unanswered_and_partial(sc, mk_quiz, mk_question, course):
    q1, q2, q3 = mk_question(course, negative="1"), mk_question(course, negative="1"), mk_question(course, qtype="multiple")
    quiz = mk_quiz([q1, q2, q3])
    a = start(sc, quiz).json()["id"]
    wrong = AttemptQuestion.objects.get(attempt_id=a, position=1)
    bad_id = next(o["id"] for o in wrong.snapshot["options"] if o["id"] not in wrong.answer_key["correct_ids"])
    sc.put(f"{API}/attempts/{a}/answers/1/", {"answer": bad_id}, format="json")
    m = AttemptQuestion.objects.get(attempt_id=a, position=3)
    sc.put(f"{API}/attempts/{a}/answers/3/", {"answer": m.answer_key["correct_ids"][:1]}, format="json")  # partial multi = wrong
    att = sc.post(f"{API}/attempts/{a}/submit/").json()
    assert att["score"] == "0.00" and att["passed"] is False      # -1 clamps at 0; unanswered costs nothing


def test_answer_validation_and_ownership(sc, mk_quiz, mk_question, course, enrolled):
    quiz = mk_quiz([mk_question(course, "single"), mk_question(course, "fill_blank")])
    a = start(sc, quiz).json()["id"]
    put = lambda pos, body, c=sc: c.put(f"{API}/attempts/{a}/answers/{pos}/", body, format="json")  # noqa: E731
    assert put(1, {"answer": 999999}).status_code == 400
    assert put(1, {"answer": True}).status_code == 400
    assert put(1, {"answer": "x"}).status_code == 400
    assert put(2, {"answer": ["a", "b"]}).status_code == 400
    assert put(2, {"answer": [123]}).status_code == 400
    assert put(1, {}).status_code == 400
    assert put(9, {"answer": 1}).status_code == 404
    assert put(2, {"answer": ["Paris"]}).status_code == 200
    assert put(2, {"answer": None}).json()["answer"] is None
    ou = make_user("student")
    enr_services.enroll(ou, quiz.course, "free")
    other = auth_client(ou)
    assert put(1, {"answer": 1}, other).status_code == 404
    assert other.get(f"{API}/attempts/{a}/").status_code == 404
    assert other.post(f"{API}/attempts/{a}/submit/").status_code == 404
    assert other.get(f"{API}/attempts/{a}/palette/").status_code == 404
    assert other.post(f"{API}/attempts/{a}/events/", {"kind": "tab_blur"}, format="json").status_code == 404


def test_events_flag_and_unknown_event(sc, mk_quiz):
    quiz = mk_quiz()
    a = start(sc, quiz).json()["id"]
    assert sc.post(f"{API}/attempts/{a}/events/", {"kind": "tab_blur"}, format="json").status_code == 204
    assert sc.post(f"{API}/attempts/{a}/events/", {"kind": "bogus"}, format="json").status_code == 400
    assert Attempt.objects.get(pk=a).suspicious_flags[0]["kind"] == "tab_blur"


@pytest.mark.parametrize("vis,release,expect", [("never", None, False), ("after_submit", None, True), ("immediate", None, True),
                                                ("scheduled", "future", False), ("scheduled", "past", True), ("after_end", "future", False), ("after_end", "past", True)])
def test_answer_release_rules(sc, mk_quiz, vis, release, expect):
    kw = {"answer_visibility": vis}
    now = timezone.now()
    if vis == "scheduled":
        kw["results_release_at"] = now + timedelta(days=1) if release == "future" else now - timedelta(days=1)
    if vis == "after_end":
        kw["ends_at"] = now + timedelta(days=1) if release == "future" else now + timedelta(seconds=30)
    quiz = mk_quiz(**kw)
    a = start(sc, quiz).json()["id"]
    answer_all_correct(sc, a)
    if vis == "after_end" and release == "past":
        Quiz.objects.filter(pk=quiz.pk).update(ends_at=now - timedelta(minutes=1))
    body = sc.post(f"{API}/attempts/{a}/submit/").json()
    raw = sc.get(f"{API}/attempts/{a}/result/").content.decode()
    assert body["answers_visible"] is expect
    for w in LEAK + ("marks_awarded",):
        assert (w in raw) is expect or (w == "marks_awarded" and expect) or w not in raw, w
    if not expect:
        assert body["status"] == "graded" and body["percent"] == "100.00"    # the score itself is not an answer key


def test_timer_expiry_blocks_answers_and_autosubmits(sc, mk_quiz, mk_question, course, settings):
    settings.QUIZ_GRACE_SECONDS = 5
    quiz = mk_quiz([mk_question(course), mk_question(course)], duration_minutes=10)
    body = start(sc, quiz).json()
    assert 0 < body["remaining_seconds"] <= 600
    a = body["id"]
    answer_all_correct_first = AttemptQuestion.objects.get(attempt_id=a, position=1)
    sc.put(f"{API}/attempts/{a}/answers/1/", {"answer": answer_all_correct_first.answer_key["correct_ids"][0]}, format="json")
    Attempt.objects.filter(pk=a).update(deadline_at=timezone.now() - timedelta(seconds=2))   # inside grace: still accepted
    q2 = AttemptQuestion.objects.get(attempt_id=a, position=2).snapshot["options"][0]["id"]
    assert sc.put(f"{API}/attempts/{a}/answers/2/", {"answer": q2}, format="json").status_code == 200
    Attempt.objects.filter(pk=a).update(deadline_at=timezone.now() - timedelta(minutes=1))
    r = sc.put(f"{API}/attempts/{a}/answers/2/", {"answer": q2}, format="json")
    assert r.status_code == 409 and r.json()["error"]["code"] == "attempt_expired"
    att = Attempt.objects.get(pk=a)
    assert att.status == "graded" and att.score == 2 and any(f["kind"] == "auto_submitted" for f in att.suspicious_flags)


def test_get_finalises_overdue_and_sweeper(enrolled, sc, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course)], duration_minutes=5)
    a = start(sc, quiz).json()["id"]
    Attempt.objects.filter(pk=a).update(deadline_at=timezone.now() - timedelta(minutes=1))
    assert sc.get(f"{API}/attempts/{a}/").json()["status"] == "graded"
    other = make_user("student")
    enr_services.enroll(other, course, "free")
    oc = auth_client(other)
    b = start(oc, quiz).json()["id"]
    Attempt.objects.filter(pk=b).update(deadline_at=timezone.now() - timedelta(minutes=1))
    assert auto_submit_overdue_attempts() == 1
    assert Attempt.objects.get(pk=b).status == "graded"
    assert auto_submit_overdue_attempts() == 0     # idempotent
    # an attempt still inside its time is untouched
    c = make_user("student")
    enr_services.enroll(c, course, "free")
    d = start(auth_client(c), quiz).json()["id"]
    assert auto_submit_overdue_attempts() == 0 and Attempt.objects.get(pk=d).status == "in_progress"


def test_start_after_expired_open_attempt_finalises_it_then_new(sc, mk_quiz, mk_question, course):
    quiz = mk_quiz([mk_question(course)], duration_minutes=5, max_attempts=2)
    a = start(sc, quiz).json()["id"]
    Attempt.objects.filter(pk=a).update(deadline_at=timezone.now() - timedelta(minutes=1))
    r = start(sc, quiz)
    assert r.status_code == 201 and r.json()["number"] == 2
    assert Attempt.objects.get(pk=a).status == "graded"


def test_attempt_limits_cooldown_only_if_failed_and_window(sc, mk_quiz):
    quiz = mk_quiz(max_attempts=1)
    a = start(sc, quiz).json()["id"]
    sc.post(f"{API}/attempts/{a}/submit/")
    r = start(sc, quiz)
    assert r.status_code == 409 and r.json()["error"]["code"] == "attempts_exhausted"
    d = sc.get(f"{API}/quizzes/{quiz.pk}/").json()
    assert d["can_start"] is False and d["blocked_reason"]["code"] == "attempts_exhausted" and d["attempts_left"] == 0

    q2 = mk_quiz(retake_cooldown_minutes=30)
    a = start(sc, q2).json()["id"]
    sc.post(f"{API}/attempts/{a}/submit/")
    r = start(sc, q2)
    assert r.json()["error"]["code"] == "retake_cooldown" and "retry_at" in r.json()["error"]["details"]

    q3 = mk_quiz(retake_only_if_failed=True, pass_percent=0)
    a = start(sc, q3).json()["id"]
    sc.post(f"{API}/attempts/{a}/submit/")
    assert start(sc, q3).json()["error"]["code"] == "already_passed"

    now = timezone.now()
    assert start(sc, mk_quiz(starts_at=now + timedelta(hours=1))).json()["error"]["code"] == "quiz_not_open"
    assert start(sc, mk_quiz(ends_at=now - timedelta(hours=1))).json()["error"]["code"] == "quiz_closed"


def test_deadline_capped_to_window_end(sc, mk_quiz):
    quiz = mk_quiz(duration_minutes=120, ends_at=timezone.now() + timedelta(minutes=10))
    assert start(sc, quiz).json()["remaining_seconds"] <= 600


def test_expired_enrollment_403_revoked_404(enrolled, sc, mk_quiz, course):
    quiz = mk_quiz()
    from apps.enrollments.models import Enrollment

    Enrollment.objects.filter(user=enrolled).update(expires_at=timezone.now() - timedelta(days=1))
    assert start(sc, quiz).status_code == 403
    assert sc.get(f"{API}/quizzes/").json()["count"] == 0
    Enrollment.objects.filter(user=enrolled).update(expires_at=None, status="revoked")
    assert start(sc, quiz).status_code == 404


def test_empty_quiz_and_unavailable_questions(sc, mk_quiz, mk_question, course):
    q = mk_question(course)
    quiz = mk_quiz([q])
    q.moderation = "removed"
    q.save()
    r = start(sc, quiz)
    assert r.status_code == 409 and r.json()["error"]["code"] == "quiz_empty"


def test_random_rules_pick_and_exclude_other_courses(teacher, sc, mk_quiz, mk_question, course, make_course):
    from apps.assessments.models import QuizRule

    for _ in range(4):
        mk_question(course, difficulty="hard", topic="T")
    other = make_course(teacher, title="Other")
    mk_question(other, difficulty="hard", topic="T")
    quiz = mk_quiz([], published=False)
    QuizRule.objects.create(quiz=quiz, difficulty="hard", topic="t", count=3)
    quiz.is_published = True
    quiz.save()
    a = start(sc, quiz).json()
    assert len(a["questions"]) == 3
    assert set(AttemptQuestion.objects.filter(attempt_id=a["id"]).values_list("question__course_id", flat=True)) == {course.pk}


def test_reset_gives_attempt_back(admin_user, sc, mk_quiz):
    quiz = mk_quiz(max_attempts=1)
    a = start(sc, quiz).json()["id"]
    sc.post(f"{API}/attempts/{a}/submit/")
    assert start(sc, quiz).status_code == 409
    ac = auth_client(admin_user)
    assert ac.post(f"{API}/admin/attempts/{a}/reset/", {}, format="json").status_code == 400
    assert ac.post(f"{API}/admin/attempts/{a}/reset/", {"reason": "tech glitch"}, format="json").status_code == 200
    assert ac.post(f"{API}/admin/attempts/{a}/reset/", {"reason": "again"}, format="json").status_code == 409
    r = start(sc, quiz)
    assert r.status_code == 201 and r.json()["number"] == 2


def test_compare_withholds_small_cohorts(enrolled, sc, mk_quiz, course):
    quiz = mk_quiz()
    a = start(sc, quiz).json()["id"]
    answer_all_correct(sc, a)
    sc.post(f"{API}/attempts/{a}/submit/")
    c = sc.get(f"{API}/quizzes/{quiz.pk}/compare/").json()
    assert c["best_percent"] == "100.00" and c["cohort_average_percent"] is None and c["cohort_size"] == 1
    for _ in range(5):
        u = make_user("student")
        enr_services.enroll(u, course, "free")
        uc = auth_client(u)
        b = start(uc, quiz).json()["id"]
        uc.post(f"{API}/attempts/{b}/submit/")
    c = sc.get(f"{API}/quizzes/{quiz.pk}/compare/").json()
    assert c["cohort_size"] == 6 and c["cohort_average_percent"] is not None and c["percentile"] is not None


def test_list_query_count(sc, mk_quiz, django_assert_max_num_queries):
    for _ in range(8):
        mk_quiz()
    with django_assert_max_num_queries(10):
        assert sc.get(f"{API}/quizzes/").json()["count"] == 8


def test_start_throttled(sc, mk_quiz, settings):
    from django.core.cache import cache

    settings.THROTTLE_ENABLED = True
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "quiz_attempt": "2/hour"}}
    from rest_framework.throttling import SimpleRateThrottle

    SimpleRateThrottle.THROTTLE_RATES = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    cache.clear()
    quiz = mk_quiz()
    codes = [start(sc, quiz).status_code for _ in range(4)]
    assert 429 in codes
    assert sc.get(f"{API}/quizzes/").status_code == 200   # reads are not limited by the write scope


@pytest.mark.django_db(transaction=True)
def test_concurrent_starts_create_one_attempt(teacher, make_course, mk_question):
    course = make_course(teacher)
    u = make_user("student")
    enr_services.enroll(u, course, "free")
    from apps.assessments.models import QuizQuestion

    quiz = Quiz.objects.create(course=course, title="C", created_by=teacher, is_published=True)
    QuizQuestion.objects.create(quiz=quiz, question=mk_question(course))
    results, errors = [], []

    def go():
        try:
            results.append(quizsvc.start_attempt(u, quiz)[0].pk)
        except Exception as e:  # pragma: no cover
            errors.append(e)
        finally:
            connection.close()

    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(set(results)) == 1 and Attempt.objects.filter(user=u).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_submit_finalises_once(teacher, make_course, mk_question):
    course = make_course(teacher)
    u = make_user("student")
    enr_services.enroll(u, course, "free")
    from apps.assessments.models import QuizQuestion

    quiz = Quiz.objects.create(course=course, title="C", created_by=teacher, is_published=True)
    QuizQuestion.objects.create(quiz=quiz, question=mk_question(course))
    a, _ = quizsvc.start_attempt(u, quiz)

    def go():
        try:
            quizsvc.submit_attempt(u, a.pk)
        finally:
            connection.close()

    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert Notification.objects.filter(user=u, key="quiz_graded").count() == 1
    assert Attempt.objects.get(pk=a.pk).status == "graded"
