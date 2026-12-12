from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.assessments.models import Assignment, Attempt, Question, Quiz, QuizQuestion, Submission
from apps.catalog.models import Course, Lesson, Section
from apps.engagement.models import Announcement, LiveClass, Notification, StreakState
from apps.enrollments import progress, services
from apps.enrollments.models import Enrollment, LearningActivity, LessonProgress
from conftest import auth_client, make_user

from .conftest import backdate_heartbeat

pytestmark = pytest.mark.django_db
API = "/api/v1"


# ================================================================== dashboard
def test_dashboard_roles(client, sc, tc, staff):
    assert client.get(f"{API}/student/dashboard/").status_code == 401
    assert sc.get(f"{API}/student/dashboard/").status_code == 200
    assert tc.get(f"{API}/student/dashboard/").status_code == 403
    for c in staff.values():
        assert c.get(f"{API}/student/dashboard/").status_code == 403


def test_dashboard_empty_student_has_real_zeroes(client):
    c = auth_client(make_user("student"))
    d = c.get(f"{API}/student/dashboard/").json()
    assert d["welcome"]["has_courses"] is False
    assert d["stats"] == {"enrolled": 0, "in_progress": 0, "completed_courses": 0, "certificates": 0, "learning_hours": 0, "points": 0, "badges": 0}
    assert d["streak"]["current"] == 0 and d["continue_learning"] == [] and d["enrolled_courses"] == []
    assert len(d["weekly_learning"]["days"]) == 7 and d["daily_goal"]["minutes"] == 30


def test_dashboard_uses_stored_data(sc, enrolled, course, enr, lessons, teacher, make_course):
    now = timezone.now()
    LiveClass.objects.create(course=course, title="Doubt clearing", start_at=now + timedelta(days=1), join_url="https://meet.example.com/x")
    LiveClass.objects.create(course=course, title="Old", start_at=now - timedelta(days=1), join_url="https://meet.example.com/y")
    LiveClass.objects.create(course=course, title="Cancelled", start_at=now + timedelta(days=2), join_url="https://meet.example.com/z", is_cancelled=True)
    a1 = Assignment.objects.create(course=course, title="Essay", due_at=now + timedelta(days=3), is_published=True)
    a2 = Assignment.objects.create(course=course, title="Done already", due_at=now + timedelta(days=3), is_published=True)
    Assignment.objects.create(course=course, title="Draft", due_at=now + timedelta(days=3), is_published=False)
    Submission.objects.create(assignment=a2, user=enrolled, text="x")
    Quiz.objects.create(course=course, title="Scheduled", is_published=True, starts_at=now + timedelta(days=2))
    Quiz.objects.create(course=course, title="Unscheduled", is_published=True)
    Announcement.objects.create(course=course, author=course.teacher, title="Welcome", body="hi")
    Announcement.objects.create(title="Platform", body="maintenance")
    Announcement.objects.create(course=course, title="Later", body="x", publish_at=now + timedelta(days=1))
    other = make_course(teacher, title="Other course")
    Announcement.objects.create(course=other, title="Not mine", body="x")
    Notification.objects.create(user=enrolled, category="x", key="k", title="n1", body="b")
    LearningActivity.objects.create(user=enrolled, course=course, day=timezone.localdate(), seconds=5400)
    LearningActivity.objects.create(user=enrolled, course=course, day=timezone.localdate() - timedelta(days=2), seconds=1800)
    StreakState.objects.create(user=enrolled, current=3, longest=5, last_active_date=timezone.localdate())
    Enrollment.objects.filter(pk=enr.pk).update(last_lesson=lessons[0], last_accessed_at=now)
    LessonProgress.objects.create(enrollment=enr, lesson=lessons[0], position_seconds=42)
    d = sc.get(f"{API}/student/dashboard/").json()
    assert [c["title"] for c in d["upcoming_live_classes"]] == ["Doubt clearing"]
    assert [a["title"] for a in d["assignment_deadlines"]] == ["Essay"] and a1.pk == d["assignment_deadlines"][0]["id"]
    assert [q["title"] for q in d["quiz_schedule"]] == ["Scheduled"]
    assert {a["title"] for a in d["announcements"]} == {"Welcome", "Platform"}
    assert d["notifications"]["unread"] == 1
    assert d["stats"]["learning_hours"] == 2.0 and d["streak"]["current"] == 3 and d["streak"]["longest"] == 5
    assert d["weekly_learning"]["total_hours"] == 2.0 and sum(x["minutes"] for x in d["weekly_learning"]["days"]) == 120
    assert d["daily_goal"]["today_minutes"] == 90 and d["daily_goal"]["met"] is True
    assert d["continue_learning"][0]["resume"] == {"lesson_id": lessons[0].pk, "lesson_title": lessons[0].title, "position_seconds": 42}
    assert [c["id"] for c in d["recommended_courses"]] == [other.pk]     # never the course already owned


def test_dashboard_streak_resets_when_stale(sc, enrolled):
    StreakState.objects.create(user=enrolled, current=9, longest=9, last_active_date=timezone.localdate() - timedelta(days=3))
    assert sc.get(f"{API}/student/dashboard/").json()["streak"] == {"current": 0, "longest": 9, "last_active_date": str(timezone.localdate() - timedelta(days=3))}


def test_dashboard_topics_strengths_and_weak(sc, enrolled, course, teacher):
    from apps.assessments.models import AttemptAnswer, AttemptQuestion

    quiz = Quiz.objects.create(course=course, title="Q", is_published=True)
    att = Attempt.objects.create(quiz=quiz, user=enrolled, number=1, status="graded", percent=Decimal("50"))
    for i, (topic, ok) in enumerate([("loops", True)] * 3 + [("recursion", False)] * 3 + [("tiny", True)]):
        q = Question.objects.create(owner=teacher, course=course, type="single", text=f"q{i}", marks=1, topic=topic)
        aq = AttemptQuestion.objects.create(attempt=att, question=q, position=i, type="single", marks=1, snapshot={})
        AttemptAnswer.objects.create(attempt_question=aq, is_correct=ok)
    d = sc.get(f"{API}/student/dashboard/").json()
    assert [t["topic"] for t in d["strengths"]] == ["loops"] and [t["topic"] for t in d["weak_topics"]] == ["recursion"]   # 'tiny' has too few answers


def test_dashboard_query_count_constant(enrolled, make_course, teacher):
    c = auth_client(enrolled)

    def count():
        with CaptureQueriesContext(connection) as q:
            assert c.get(f"{API}/student/dashboard/").status_code == 200
        return len(q)

    services.enroll(enrolled, make_course(teacher, title="A"), "free")
    count()   # warm-up (first call pays one-off cache/session queries)
    one = count()
    for i in range(5):
        cc = make_course(teacher, title=f"C{i}")
        services.enroll(enrolled, cc, "free")
        LiveClass.objects.create(course=cc, title="L", start_at=timezone.now() + timedelta(days=1), join_url="https://m.example.com/a")
    assert count() == one and one < 30


# ================================================================== my courses
@pytest.fixture
def shelf(enrolled, course, teacher, make_course):
    """One enrollment in each display status (the default fixture enrollment is removed so counts are exact)."""
    now = timezone.now()
    Enrollment.objects.filter(user=enrolled, course=course).delete()
    mk = lambda t: make_course(teacher, title=t)
    out = {}
    out["not-started"] = services.enroll(enrolled, mk("Not started"), "free")[0]
    e = services.enroll(enrolled, mk("In progress"), "free")[0]
    Enrollment.objects.filter(pk=e.pk).update(progress_percent=40, last_accessed_at=now)
    out["in-progress"] = e
    e = services.enroll(enrolled, mk("Completed"), "free")[0]
    Enrollment.objects.filter(pk=e.pk).update(status="completed", completed_at=now, progress_percent=100)
    out["completed"] = e
    e = services.enroll(enrolled, mk("Expired"), "free")[0]
    Enrollment.objects.filter(pk=e.pk).update(expires_at=now - timedelta(days=1))
    out["expired"] = e
    arch = mk("Archived")
    services.enroll(enrolled, arch, "free")
    Course.objects.filter(pk=arch.pk).update(status="archived")
    out["archived"] = Enrollment.objects.get(user=enrolled, course=arch)
    rv = services.enroll(enrolled, mk("Revoked"), "free")[0]
    services.revoke(None, rv)
    return out


def test_my_courses_roles(client, sc, tc, staff):
    assert client.get(f"{API}/my-courses/").status_code == 401
    assert tc.get(f"{API}/my-courses/").status_code == 403
    assert all(c.get(f"{API}/my-courses/").status_code == 403 for c in staff.values())


@pytest.mark.parametrize("name", ["in-progress", "completed", "not-started", "archived", "expired"])
def test_my_courses_status_filters(sc, shelf, name):
    r = sc.get(f"{API}/my-courses/?status={name}").json()
    assert [x["enrollment_id"] for x in r["results"]] == [shelf[name].pk]
    assert r["results"][0]["display_status"] == name


def test_my_courses_all_excludes_revoked_and_orders_recent_first(sc, shelf):
    r = sc.get(f"{API}/my-courses/").json()
    assert r["count"] == 5 and "Revoked" not in [x["course"]["title"] for x in r["results"]]
    assert r["results"][0]["course"]["title"] == "In progress"      # the only one with last_accessed_at set... completed has none
    assert sc.get(f"{API}/my-courses/?status=bogus").status_code == 400


def test_my_courses_search_ordering_pagination(sc, shelf, teacher):
    assert [x["course"]["title"] for x in sc.get(f"{API}/my-courses/?q=progress").json()["results"]] == ["In progress"]
    assert sc.get(f"{API}/my-courses/?q={teacher.name}").json()["count"] == 5
    assert sc.get(f"{API}/my-courses/?q=zzzz").json()["count"] == 0
    titles = [x["course"]["title"] for x in sc.get(f"{API}/my-courses/?ordering=title").json()["results"]]
    assert titles == sorted(titles)
    p1 = sc.get(f"{API}/my-courses/?page_size=2").json()
    assert len(p1["results"]) == 2 and p1["count"] == 5 and p1["next"]


def test_my_courses_progress_counts_and_isolation(sc, enrolled, course, enr, lessons, other_student):
    LessonProgress.objects.create(enrollment=enr, lesson=lessons[0], completed=True, completed_at=timezone.now())
    progress.recalc(enr)
    row = sc.get(f"{API}/my-courses/").json()["results"][0]
    assert (row["lessons_total"], row["lessons_done"], row["progress_percent"]) == (3, 1, "33.33")
    assert row["access"]["lifetime"] is True
    assert auth_client(other_student).get(f"{API}/my-courses/").json()["count"] == 0


def test_my_courses_query_count_constant(sc, enrolled, teacher, make_course):
    def count():
        with CaptureQueriesContext(connection) as q:
            assert sc.get(f"{API}/my-courses/").status_code == 200
        return len(q)

    services.enroll(enrolled, make_course(teacher, title="One"), "free")
    count()
    one = count()
    for i in range(6):
        services.enroll(enrolled, make_course(teacher, title=f"M{i}"), "free")
    assert count() == one


def test_my_courses_hides_deleted_course(sc, course, enr):
    Course.objects.filter(pk=course.pk).update(deleted_at=timezone.now())
    assert sc.get(f"{API}/my-courses/").json()["count"] == 0
    assert sc.get(f"{API}/my-courses/{course.pk}/outline/").status_code == 404


# ================================================================== outline
def test_outline_roles_and_idor(client, sc, tc, course, other_student, staff):
    url = f"{API}/my-courses/{course.pk}/outline/"
    assert client.get(url).status_code == 401
    assert sc.get(url).status_code == 200
    assert auth_client(other_student).get(url).status_code == 404          # not enrolled: no existence leak
    assert tc.get(url).status_code == 403
    assert all(c.get(url).status_code == 403 for c in staff.values())
    assert sc.get(f"{API}/my-courses/999999/outline/").status_code == 404


def test_outline_structure_prev_next_resume(sc, course, enr, lessons):
    o = sc.get(f"{API}/my-courses/{course.pk}/outline/").json()
    assert [s["title"] for s in o["sections"]] == ["Basics", "Advanced"]
    flat = [l for s in o["sections"] for l in s["lessons"]]
    assert [l["id"] for l in flat] == [l.pk for l in lessons]
    assert flat[0]["previous_lesson_id"] is None and flat[0]["next_lesson_id"] == lessons[1].pk
    assert flat[1]["previous_lesson_id"] == lessons[0].pk and flat[1]["next_lesson_id"] == lessons[2].pk       # next crosses section boundary
    assert flat[2]["next_lesson_id"] is None
    assert o["resume"] == {"lesson_id": lessons[0].pk, "position_seconds": 0}
    assert o["access"]["lifetime"] and o["access"]["active"] and o["access"]["label"] == "Lifetime access"
    assert o["sections"][0]["progress"] == {"lessons": 2, "completed": 0, "percent": "0.00"}
    assert "text_content" not in flat[0]               # outline never carries content


def test_outline_progress_and_resume_point(sc, course, enr, lessons):
    LessonProgress.objects.create(enrollment=enr, lesson=lessons[0], completed=True, completed_at=timezone.now(), watched_seconds=300)
    LessonProgress.objects.create(enrollment=enr, lesson=lessons[1], position_seconds=77)
    Enrollment.objects.filter(pk=enr.pk).update(last_lesson=lessons[1])
    o = sc.get(f"{API}/my-courses/{course.pk}/outline/").json()
    assert o["sections"][0]["progress"]["completed"] == 1 and o["sections"][0]["progress"]["percent"] == "50.00"
    assert o["resume"] == {"lesson_id": lessons[1].pk, "position_seconds": 77}


def test_outline_drip_and_prerequisite_locks(sc, course, enr, lessons):
    Lesson.objects.filter(pk=lessons[1].pk).update(prerequisite=lessons[0])
    Lesson.objects.filter(pk=lessons[2].pk).update(drip_days=7)
    o = sc.get(f"{API}/my-courses/{course.pk}/outline/").json()
    l = {x["id"]: x for s in o["sections"] for x in s["lessons"]}
    assert l[lessons[1].pk]["lock"] == {"reason": "prerequisite", "lesson_id": lessons[0].pk}
    assert l[lessons[2].pk]["lock"]["reason"] == "drip" and l[lessons[2].pk]["lock"]["opens_at"]
    assert l[lessons[0].pk]["locked"] is False
    LessonProgress.objects.create(enrollment=enr, lesson=lessons[0], completed=True, completed_at=timezone.now())
    Enrollment.objects.filter(pk=enr.pk).update(created_at=timezone.now() - timedelta(days=8))
    l = {x["id"]: x for s in sc.get(f"{API}/my-courses/{course.pk}/outline/").json()["sections"] for x in s["lessons"]}
    assert not l[lessons[1].pk]["locked"] and not l[lessons[2].pk]["locked"]


def test_outline_resume_skips_locked_last_lesson(sc, course, enr, lessons):
    Enrollment.objects.filter(pk=enr.pk).update(last_lesson=lessons[1])
    Lesson.objects.filter(pk=lessons[1].pk).update(prerequisite=lessons[0])
    assert sc.get(f"{API}/my-courses/{course.pk}/outline/").json()["resume"]["lesson_id"] == lessons[0].pk


def test_outline_expired_access_and_expiry_display(sc, course, enr, lessons):
    Enrollment.objects.filter(pk=enr.pk).update(expires_at=timezone.now() + timedelta(days=10, hours=1))
    o = sc.get(f"{API}/my-courses/{course.pk}/outline/").json()
    assert o["access"]["lifetime"] is False and o["access"]["days_left"] == 10 and o["access"]["label"] == "10 days left"
    Enrollment.objects.filter(pk=enr.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    o = sc.get(f"{API}/my-courses/{course.pk}/outline/").json()
    assert o["access"]["active"] is False and o["resume"] is None and o["enrollment"]["display_status"] == "expired"
    assert all(l["lock"] == {"reason": "access_expired"} for s in o["sections"] for l in s["lessons"])


def test_outline_hides_inactive_lessons_and_sections(sc, course, enr, lessons):
    Lesson.objects.filter(pk=lessons[1].pk).update(is_active=False)
    Section.objects.filter(course=course, title="Advanced").update(is_active=False)
    flat = [l["id"] for s in sc.get(f"{API}/my-courses/{course.pk}/outline/").json()["sections"] for l in s["lessons"]]
    assert flat == [lessons[0].pk]


def test_outline_query_count_independent_of_lessons(sc, course, enr, lessons):
    def count():
        with CaptureQueriesContext(connection) as q:
            sc.get(f"{API}/my-courses/{course.pk}/outline/")
        return len(q)

    count()
    base = count()
    s = course.sections.first()
    for i in range(10):
        Lesson.objects.create(section=s, title=f"x{i}", type="text", position=10 + i, drip_days=1, prerequisite=lessons[0])
    assert count() == base


def test_revoked_enrollment_loses_course(sc, course, enr):
    services.revoke(None, enr)
    assert sc.get(f"{API}/my-courses/{course.pk}/outline/").status_code == 404


# ================================================================== lesson content
def lesson_url(course, lesson, tail=""):
    return f"{API}/my-courses/{course.pk}/lessons/{lesson.pk}/{tail}"


def test_lesson_content_roles(client, sc, tc, course, lessons, other_student, staff):
    assert client.get(lesson_url(course, lessons[0])).status_code == 401
    r = sc.get(lesson_url(course, lessons[0]))
    assert r.status_code == 200 and r.json()["text_content"] == "hello"
    assert auth_client(other_student).get(lesson_url(course, lessons[0])).status_code == 404
    assert tc.get(lesson_url(course, lessons[0])).status_code == 403
    assert all(c.get(lesson_url(course, lessons[0])).status_code == 403 for c in staff.values())


def test_lesson_content_payload_and_resume_side_effect(sc, course, enr, lessons):
    j = sc.get(lesson_url(course, lessons[1])).json()
    assert j["previous_lesson_id"] == lessons[0].pk and j["next_lesson_id"] == lessons[2].pk and j["section"]["title"] == "Basics"
    assert j["progress"] == {"completed": False, "watched_seconds": 0, "position_seconds": 0}
    enr.refresh_from_db()
    assert enr.last_lesson_id == lessons[1].pk and enr.last_accessed_at is not None


def test_lesson_from_another_course_is_404(sc, course, enr, teacher, make_course):
    other = make_course(teacher, title="Other")
    foreign = Lesson.objects.filter(section__course=other).first()
    assert sc.get(lesson_url(course, foreign)).status_code == 404
    assert sc.get(f"{API}/my-courses/{other.pk}/lessons/{foreign.pk}/").status_code == 404     # not enrolled in that one


def test_lesson_locked_and_expired_are_403(sc, course, enr, lessons):
    Lesson.objects.filter(pk=lessons[1].pk).update(prerequisite=lessons[0])
    r = sc.get(lesson_url(course, lessons[1]))
    assert r.status_code == 403 and r.json()["error"]["code"] == "lesson_locked" and r.json()["error"]["details"]["reason"] == "prerequisite"
    assert "text_content" not in r.content.decode()
    Enrollment.objects.filter(pk=enr.pk).update(expires_at=timezone.now() - timedelta(seconds=5))
    r = sc.get(lesson_url(course, lessons[0]))
    assert r.status_code == 403 and r.json()["error"]["code"] == "access_expired"


def test_inactive_lesson_is_404(sc, course, enr, lessons):
    Lesson.objects.filter(pk=lessons[0].pk).update(is_active=False)
    assert sc.get(lesson_url(course, lessons[0])).status_code == 404


def test_video_lesson_signed_urls_and_watermark(sc, course, enr, lessons):
    Lesson.objects.filter(pk=lessons[0].pk).update(type="video", video_provider_ref="abc123")
    j = sc.get(lesson_url(course, lessons[0])).json()
    assert j["video_provider_ref"] == "abc123" and j["playback"]["watermark"]["enabled"] and "pip_supported" in j["playback"]


# ================================================================== heartbeat / completion
@pytest.fixture
def video(course, lessons):
    l = lessons[0]
    Lesson.objects.filter(pk=l.pk).update(type="video", duration_seconds=100, completion_mode="auto", min_watch_percent=80)
    l.refresh_from_db()
    return l


def hb(sc, course, lesson, pos, speed=1):
    return sc.post(lesson_url(course, lesson, "heartbeat/"), {"position_seconds": pos, "speed": speed}, format="json")


def test_heartbeat_roles(client, sc, tc, course, video, other_student, staff):
    assert client.post(lesson_url(course, video, "heartbeat/"), {"position_seconds": 1}, format="json").status_code == 401
    assert hb(auth_client(other_student), course, video, 1).status_code == 404
    assert hb(tc, course, video, 1).status_code == 403
    assert all(hb(c, course, video, 1).status_code == 403 for c in staff.values())
    assert hb(sc, course, video, 1).status_code == 200


@pytest.mark.parametrize("body", [{}, {"position_seconds": -1}, {"position_seconds": "x"}, {"position_seconds": 999999}, {"position_seconds": 5, "speed": 99}, {"position_seconds": 5, "speed": 0}])
def test_heartbeat_validation(sc, course, video, body):
    assert sc.post(lesson_url(course, video, "heartbeat/"), body, format="json").status_code == 400


def test_heartbeat_server_credits_time_and_completes_video(sc, course, enr, video, lessons):
    assert hb(sc, course, video, 0).json()["watched_seconds"] == 0
    # client claims to have jumped to the end 6 seconds later: credit is bounded by wall clock x max speed, never by the claimed position
    backdate_heartbeat(enr, video, 6)
    r = hb(sc, course, video, 100).json()
    assert r["watched_seconds"] <= 15 and r["completed"] is False
    assert r["position_seconds"] == 100
    for pos in (0, 30, 60, 90):      # the learner seeks back and genuinely watches
        backdate_heartbeat(enr, video, 30)
        r = hb(sc, course, video, pos).json()
        if pos == 0:
            assert r["completed"] is False
    assert r["completed"] is True and r["progress_percent"] == "33.33"
    # LearningActivity credited, streak started
    assert LearningActivity.objects.filter(user=enr.user, course=course).first().seconds >= 80
    assert StreakState.objects.get(user=enr.user).current == 1


def test_heartbeat_too_frequent_ignored_and_resume_saved(sc, course, enr, video):
    hb(sc, course, video, 10)
    assert hb(sc, course, video, 50).json()["position_seconds"] == 10        # < min interval: ignored
    backdate_heartbeat(enr, video, 20)
    assert hb(sc, course, video, 30).json()["position_seconds"] == 30


def test_heartbeat_blocked_when_locked_or_expired(sc, course, enr, video, lessons):
    Lesson.objects.filter(pk=video.pk).update(prerequisite=lessons[1])
    r = hb(sc, course, video, 5)
    assert r.status_code == 403 and r.json()["error"]["code"] == "lesson_locked"
    Lesson.objects.filter(pk=video.pk).update(prerequisite=None)
    Enrollment.objects.filter(pk=enr.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    assert hb(sc, course, video, 5).json()["error"]["code"] == "access_expired"


def test_heartbeat_is_throttled(sc, course, video, settings):
    settings.THROTTLE_ENABLED = True
    from rest_framework.settings import api_settings
    from rest_framework.throttling import ScopedRateThrottle

    rates = dict(ScopedRateThrottle.THROTTLE_RATES)
    ScopedRateThrottle.THROTTLE_RATES = {**rates, "heartbeat": "3/min"}
    try:
        codes = [hb(sc, course, video, 1).status_code for _ in range(5)]
    finally:
        ScopedRateThrottle.THROTTLE_RATES = rates
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_manual_complete_text_lesson_updates_progress_and_awards(sc, course, enr, lessons):
    r = sc.post(lesson_url(course, lessons[0], "complete/"))
    assert r.status_code == 200 and r.json()["completed"] and r.json()["progress_percent"] == "33.33" and r.json()["course_completed"] is False
    assert sc.post(lesson_url(course, lessons[0], "complete/")).status_code == 200      # idempotent
    assert LessonProgress.objects.filter(enrollment=enr, completed=True).count() == 1
    from apps.engagement.models import PointsLedger

    assert PointsLedger.objects.filter(user=enr.user, reason="lesson_completed").count() == 1


def test_complete_all_lessons_completes_course(sc, course, enr, lessons):
    for l in lessons:
        r = sc.post(lesson_url(course, l, "complete/"))
    assert r.json()["course_completed"] is True and r.json()["progress_percent"] == "100.00"
    enr.refresh_from_db()
    assert enr.status == "completed"


def test_cannot_complete_auto_video_or_assessment_or_locked(sc, course, enr, video, lessons):
    r = sc.post(lesson_url(course, video, "complete/"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "watch_required"
    Lesson.objects.filter(pk=lessons[1].pk).update(type="quiz")
    assert sc.post(lesson_url(course, lessons[1], "complete/")).json()["error"]["code"] == "assessment_required"
    Lesson.objects.filter(pk=lessons[2].pk).update(prerequisite=lessons[1])
    assert sc.post(lesson_url(course, lessons[2], "complete/")).status_code == 403
    assert not LessonProgress.objects.filter(enrollment=enr, completed=True).exists()


def test_complete_roles(client, tc, course, lessons, other_student):
    assert client.post(lesson_url(course, lessons[0], "complete/")).status_code == 401
    assert auth_client(other_student).post(lesson_url(course, lessons[0], "complete/")).status_code == 404
    assert tc.post(lesson_url(course, lessons[0], "complete/")).status_code == 403


# ================================================================== announcements
def test_course_announcements(sc, tc, client, course, other_student):
    now = timezone.now()
    Announcement.objects.create(course=course, author=course.teacher, title="Pinned", body="b", is_pinned=True)
    Announcement.objects.create(course=course, author=course.teacher, title="Teachers only", body="b", audience="teachers")
    Announcement.objects.create(course=course, author=course.teacher, title="Scheduled", body="b", publish_at=now + timedelta(hours=1))
    url = f"{API}/my-courses/{course.pk}/announcements/"
    assert [a["title"] for a in sc.get(url).json()] == ["Pinned"]
    assert client.get(url).status_code == 401 and auth_client(other_student).get(url).status_code == 404 and tc.get(url).status_code == 403
