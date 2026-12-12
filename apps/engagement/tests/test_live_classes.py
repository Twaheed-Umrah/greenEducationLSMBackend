from datetime import timedelta

import pytest
from django.utils import timezone

from apps.engagement.models import Attendance, LiveClass, Notification
from apps.engagement import services
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/"


def body(future, **kw):
    return {"title": "Week 1", "start_at": future, "join_url": "https://meet.example.com/abc", "provider": "meet", "duration_minutes": 60, **kw}


def mk(course, teacher, start=None, **kw):
    return LiveClass.objects.create(course=course, created_by=teacher, title="Live", start_at=start or timezone.now() + timedelta(minutes=5),
                                    duration_minutes=60, join_url="https://meet.example.com/x", **kw)


def test_visitor_gets_401(client, course):
    assert client.get(f"{U}teacher/courses/{course.pk}/live-classes/").status_code == 401
    assert client.post(f"{U}live-classes/1/join/").status_code == 401
    assert client.get(f"{U}student/live-classes/").status_code == 401


def test_teacher_creates_and_learners_notified(tc, course, future, learner):
    r = tc.post(f"{U}teacher/courses/{course.pk}/live-classes/", body(future), format="json")
    assert r.status_code == 201, r.content
    assert "join_url" not in r.json()[0]
    assert Notification.objects.filter(user=learner, category="announcement").exists()


def test_validation(tc, course, future):
    url = f"{U}teacher/courses/{course.pk}/live-classes/"
    past = (timezone.now() - timedelta(hours=1)).isoformat()
    assert tc.post(url, body(past), format="json").status_code == 400
    assert tc.post(url, body(future, join_url="http://insecure.example.com"), format="json").status_code == 400
    assert tc.post(url, body(future, duration_minutes=1), format="json").status_code == 400
    assert tc.post(url, body(future, title="  "), format="json").status_code == 400
    b = body(future); b.pop("join_url")
    assert tc.post(url, b, format="json").status_code == 400
    assert tc.post(url, body(future, repeat={"frequency": "weekly", "count": 53}), format="json").status_code == 400
    assert tc.post(url, body(future, repeat={"frequency": "monthly", "count": 3}), format="json").status_code == 400


def test_jitsi_room_generated_when_configured(tc, course, future, settings):
    settings.JITSI_BASE_URL = "https://jitsi.example.com"
    b = {"title": "J", "start_at": future, "provider": "jitsi"}
    r = tc.post(f"{U}teacher/courses/{course.pk}/live-classes/", b, format="json")
    assert r.status_code == 201
    assert LiveClass.objects.get(pk=r.json()[0]["id"]).join_url.startswith("https://jitsi.example.com/lms-")


def test_recurring_series(tc, course, future):
    r = tc.post(f"{U}teacher/courses/{course.pk}/live-classes/", body(future, repeat={"frequency": "weekly", "count": 4}), format="json")
    assert r.status_code == 201 and len(r.json()) == 4
    starts = LiveClass.objects.filter(course=course).order_by("start_at").values_list("start_at", flat=True)
    assert starts[1] - starts[0] == timedelta(weeks=1)


def test_other_teacher_and_student_cannot_manage(course, future, other_teacher, lc, oc):
    ot = auth_client(other_teacher)
    assert ot.post(f"{U}teacher/courses/{course.pk}/live-classes/", body(future), format="json").status_code == 404
    assert lc.post(f"{U}teacher/courses/{course.pk}/live-classes/", body(future), format="json").status_code == 403


def test_edit_cancel_idempotent(tc, course, teacher, learner):
    c = mk(course, teacher)
    assert tc.patch(f"{U}teacher/live-classes/{c.pk}/", {"title": "Renamed"}, format="json").json()["title"] == "Renamed"
    assert tc.delete(f"{U}teacher/live-classes/{c.pk}/").status_code == 200
    assert tc.delete(f"{U}teacher/live-classes/{c.pk}/").status_code == 200
    assert Notification.objects.filter(user=learner, dedupe_key=f"live-cancel:{c.pk}").count() == 1
    assert tc.patch(f"{U}teacher/live-classes/{c.pk}/", {"title": "x"}, format="json").status_code == 409


def test_staff_detail_has_link_but_student_list_does_not(tc, lc, course, teacher):
    c = mk(course, teacher)
    assert tc.get(f"{U}teacher/live-classes/{c.pk}/").json()["join_url"]
    rows = lc.get(f"{U}student/live-classes/").json()["results"]
    assert rows and all("join_url" not in r and "recording_url" not in r for r in rows)


def test_join_window_and_attendance(lc, course, teacher, learner):
    c = mk(course, teacher, start=timezone.now() + timedelta(hours=2))
    r = lc.post(f"{U}live-classes/{c.pk}/join/")
    assert r.status_code == 409 and r.json()["error"]["code"] == "class_not_open"
    c.start_at = timezone.now() - timedelta(minutes=2); c.save()
    r = lc.post(f"{U}live-classes/{c.pk}/join/")
    assert r.status_code == 200 and r.json()["join_url"]
    assert Attendance.objects.get(live_class=c, user=learner).status == "present"
    lc.post(f"{U}live-classes/{c.pk}/join/")
    assert Attendance.objects.filter(live_class=c, user=learner).count() == 1


def test_late_join_marked_late(lc, course, teacher, learner):
    c = mk(course, teacher, start=timezone.now() - timedelta(minutes=30))
    lc.post(f"{U}live-classes/{c.pk}/join/")
    assert Attendance.objects.get(live_class=c, user=learner).status == "late"


def test_join_ended_cancelled_unentitled(lc, oc, course, teacher):
    ended = mk(course, teacher, start=timezone.now() - timedelta(hours=3))
    assert lc.post(f"{U}live-classes/{ended.pk}/join/").json()["error"]["code"] == "class_ended"
    live = mk(course, teacher, start=timezone.now())
    assert oc.post(f"{U}live-classes/{live.pk}/join/").status_code == 404
    services.cancel_live_class(teacher, live)
    assert lc.post(f"{U}live-classes/{live.pk}/join/").json()["error"]["code"] == "class_cancelled"
    assert lc.post(f"{U}live-classes/99999/join/").status_code == 404


def test_full_class(course, teacher, learner):
    c = mk(course, teacher, start=timezone.now(), max_attendees=1)
    other = make_user("student")
    from apps.enrollments import services as es
    es.enroll(other, course, "free")
    assert auth_client(other).post(f"{U}live-classes/{c.pk}/join/").status_code == 200
    r = auth_client(learner).post(f"{U}live-classes/{c.pk}/join/")
    assert r.status_code == 409 and r.json()["error"]["code"] == "class_full"


def test_revoked_enrollment_loses_link(lc, course, teacher, learner):
    from apps.enrollments.models import Enrollment
    c = mk(course, teacher, start=timezone.now())
    Enrollment.objects.filter(user=learner).update(status="revoked")
    assert lc.post(f"{U}live-classes/{c.pk}/join/").status_code == 404
    assert lc.get(f"{U}student/live-classes/").json()["results"] == []


def test_attendance_report_and_override(tc, course, teacher, learner, outsider):
    c = mk(course, teacher)
    r = tc.post(f"{U}teacher/live-classes/{c.pk}/attendance/", {"user": learner.pk, "status": "present"}, format="json")
    assert r.status_code == 200
    rep = tc.get(f"{U}teacher/live-classes/{c.pk}/attendance/").json()
    assert rep["enrolled"] == 1 and rep["present"] == 1 and rep["attendance_rate"] == 100.0
    assert tc.post(f"{U}teacher/live-classes/{c.pk}/attendance/", {"user": outsider.pk, "status": "present"}, format="json").status_code == 404
    assert tc.post(f"{U}teacher/live-classes/{c.pk}/attendance/", {"user": learner.pk, "status": "bogus"}, format="json").status_code == 400
    assert tc.post(f"{U}teacher/live-classes/{c.pk}/attendance/", {"user": "x", "status": "present"}, format="json").status_code == 400


def test_recording(tc, lc, oc, course, teacher):
    c = mk(course, teacher, start=timezone.now() - timedelta(days=1))
    assert lc.get(f"{U}live-classes/{c.pk}/recording/").status_code == 404
    assert tc.put(f"{U}teacher/live-classes/{c.pk}/recording/", {"recording_url": "http://x.com/r"}, format="json").status_code == 400
    assert tc.put(f"{U}teacher/live-classes/{c.pk}/recording/", {"recording_url": "https://x.com/r"}, format="json").status_code == 200
    assert lc.get(f"{U}live-classes/{c.pk}/recording/").json()["recording_url"] == "https://x.com/r"
    assert oc.get(f"{U}live-classes/{c.pk}/recording/").status_code == 404


def test_ics_feed(lc, client, course, teacher, learner):
    c = mk(course, teacher)
    url = lc.get(f"{U}student/calendar/link/").json()["url"]
    path = url.split("testserver")[-1]
    r = client.get(path)
    assert r.status_code == 200 and "BEGIN:VEVENT" in r.content.decode() and "meet.example.com" not in r.content.decode()
    assert client.get(f"{U}calendar/garbage.ics").status_code == 404
    learner.refresh_from_db()
    learner.tokens_valid_after = timezone.now() + timedelta(seconds=5); learner.save()
    assert client.get(path).status_code == 404


def test_student_schedule_scoped(lc, oc, course, teacher):
    mk(course, teacher)
    mk(course, teacher, start=timezone.now() - timedelta(days=3))
    assert len(lc.get(f"{U}student/live-classes/").json()["results"]) == 1
    assert len(lc.get(f"{U}student/live-classes/?past=true").json()["results"]) == 1
    assert oc.get(f"{U}student/live-classes/").json()["results"] == []
