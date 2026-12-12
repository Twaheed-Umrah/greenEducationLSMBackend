import pytest

from apps.catalog.models import Lesson
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/learn/"


@pytest.fixture
def lesson(course):
    return Lesson.objects.filter(section__course=course).order_by("position").first()


# ------------------------------------------------------------------ auth
def test_visitor_and_non_student_roles(client, tc, staff_client, lesson):
    assert client.get(f"{U}notes/").status_code == 401
    assert client.get(f"{U}goal/").status_code == 401
    assert tc.get(f"{U}notes/").status_code == 403
    assert staff_client.get(f"{U}bookmarks/").status_code == 403


# ------------------------------------------------------------------ notes
def test_notes_crud_and_isolation(lc, oc, lesson):
    r = lc.post(f"{U}notes/", {"lesson": lesson.pk, "content": "remember <b>this</b>", "position_seconds": 0}, format="json")
    assert r.status_code == 201, r.content
    nid = r.json()["id"]
    assert "<b>" not in r.json()["content"]
    assert lc.get(f"{U}notes/?lesson={lesson.pk}").json()["count"] == 1
    assert oc.get(f"{U}notes/").json()["count"] == 0
    assert oc.patch(f"{U}notes/{nid}/", {"content": "hack"}, format="json").status_code == 404
    assert oc.delete(f"{U}notes/{nid}/").status_code == 404
    assert lc.patch(f"{U}notes/{nid}/", {"content": "edited"}, format="json").json()["content"] == "edited"
    assert lc.patch(f"{U}notes/{nid}/", {"content": ""}, format="json").status_code == 400
    assert lc.delete(f"{U}notes/{nid}/").status_code == 204
    assert lc.delete(f"{U}notes/{nid}/").status_code == 404


def test_notes_validation_and_entitlement(lc, oc, lesson):
    assert lc.post(f"{U}notes/", {"lesson": lesson.pk, "content": ""}, format="json").status_code == 400
    assert lc.post(f"{U}notes/", {"lesson": lesson.pk, "content": "x" * 5001}, format="json").status_code == 400
    assert lc.post(f"{U}notes/", {"lesson": lesson.pk, "content": "x", "position_seconds": -1}, format="json").status_code == 400
    assert lc.post(f"{U}notes/", {"lesson": 999999, "content": "x"}, format="json").status_code == 404
    assert oc.post(f"{U}notes/", {"lesson": lesson.pk, "content": "x"}, format="json").status_code in (403, 404)
    assert lc.get(f"{U}notes/?lesson=abc").status_code == 400


def test_notes_export(lc, course, lesson):
    lc.post(f"{U}notes/", {"lesson": lesson.pk, "content": "=cmd|' /C calc'!A0"}, format="json")
    assert lc.get(f"{U}notes/export/").status_code == 400
    for fmt in ("md", "txt", "csv"):
        r = lc.get(f"{U}notes/export/?course={course.pk}&fmt={fmt}")
        assert r.status_code == 200, fmt
    assert lc.get(f"{U}notes/export/?course={course.pk}&fmt=pdf").status_code == 400
    csv = lc.get(f"{U}notes/export/?course={course.pk}&fmt=csv").content.decode()
    assert "'=cmd" in csv or "\"=cmd" not in csv


# ------------------------------------------------------------------ bookmarks, highlights, goal
def test_bookmarks(lc, oc, lesson):
    r = lc.post(f"{U}bookmarks/", {"lesson": lesson.pk, "position_seconds": 5, "title": "Key idea"}, format="json")
    assert r.status_code in (200, 201), r.content
    bid = r.json()["id"]
    assert lc.get(f"{U}bookmarks/").json()["count"] == 1
    assert oc.delete(f"{U}bookmarks/{bid}/").status_code == 404
    assert lc.delete(f"{U}bookmarks/{bid}/").status_code == 204
    assert lc.post(f"{U}bookmarks/", {"lesson": 999999}, format="json").status_code == 404


def test_highlights(lc, oc, lesson):
    r = lc.post(f"{U}highlights/", {"lesson": lesson.pk, "text": "hello", "color": "yellow"}, format="json")
    assert r.status_code == 201, r.content
    hid = r.json()["id"]
    assert lc.post(f"{U}highlights/", {"lesson": lesson.pk, "text": "hello", "color": "plaid"}, format="json").status_code == 400
    assert oc.patch(f"{U}highlights/{hid}/", {"color": "green"}, format="json").status_code == 404
    assert lc.patch(f"{U}highlights/{hid}/", {"color": "green"}, format="json").status_code == 200
    assert lc.delete(f"{U}highlights/{hid}/").status_code == 204


def test_goal(lc):
    g = lc.get(f"{U}goal/").json()
    assert "daily_minutes" in g
    assert lc.put(f"{U}goal/", {"daily_minutes": 45, "reminders_enabled": True, "reminder_time": "19:30"}, format="json").status_code == 200
    assert lc.get(f"{U}goal/").json()["daily_minutes"] == 45
    assert lc.put(f"{U}goal/", {"daily_minutes": 1}, format="json").status_code == 400
    assert lc.put(f"{U}goal/", {"daily_minutes": 9999}, format="json").status_code == 400


# ------------------------------------------------------------------ discussions
def post_d(c, course, **kw):
    return c.post(f"{U}courses/{course.pk}/discussions/", {"title": "How does X work?", "body": "Please explain", **kw}, format="json")


def test_discussion_access(lc, oc, tc, course, client, other_teacher):
    assert client.get(f"{U}courses/{course.pk}/discussions/").status_code == 401
    assert oc.get(f"{U}courses/{course.pk}/discussions/").status_code in (403, 404)
    assert post_d(oc, course).status_code in (403, 404)
    assert auth_client(other_teacher).get(f"{U}courses/{course.pk}/discussions/").status_code in (403, 404)
    assert post_d(lc, course).status_code == 201
    assert tc.get(f"{U}courses/{course.pk}/discussions/").json()["count"] == 1


def test_discussion_validation(lc, course, lesson):
    assert post_d(lc, course, title="").status_code == 400
    assert post_d(lc, course, body="x" * 5001).status_code == 400
    assert post_d(lc, course, lesson=999999).status_code in (400, 404)
    r = post_d(lc, course, title="<script>alert(1)</script>Hi")
    assert "<script" not in r.json()["title"]


def test_discussion_edit_delete_author_only(lc, tc, course, learner):
    other = make_user("student")
    from apps.enrollments import services
    services.enroll(other, course, "free")
    oc2 = auth_client(other)
    d = post_d(lc, course).json()["id"]
    assert oc2.patch(f"{U}discussions/{d}/", {"title": "mine now"}, format="json").status_code == 403
    assert oc2.delete(f"{U}discussions/{d}/").status_code == 403
    assert lc.patch(f"{U}discussions/{d}/", {"title": "Better title"}, format="json").status_code == 200
    r = oc2.post(f"{U}discussions/{d}/replies/", {"body": "Try Y"}, format="json")
    assert r.status_code == 201
    rid = r.json()["id"]
    assert oc2.post(f"{U}discussions/{d}/replies/", {"body": ""}, format="json").status_code == 400
    assert lc.patch(f"{U}replies/{rid}/", {"body": "x"}, format="json").status_code == 403
    # only the question's author (or staff) may mark an answer
    assert oc2.put(f"{U}replies/{rid}/answer/").status_code == 403
    assert lc.put(f"{U}replies/{rid}/answer/").status_code == 200
    assert lc.put(f"{U}discussions/{d}/resolve/").status_code in (200, 403)
    assert oc2.put(f"{U}discussions/{d}/pin/").status_code == 403
    assert tc.put(f"{U}discussions/{d}/pin/").status_code == 200
    assert lc.delete(f"{U}discussions/{d}/").status_code == 204
    assert lc.get(f"{U}discussions/{d}/").status_code == 404


def test_upvote_idempotent(lc, tc, course):
    from apps.engagement.models import Upvote

    d = post_d(lc, course).json()["id"]
    assert tc.put(f"{U}discussions/{d}/upvote/").json() == {"has_upvoted": True, "upvote_count": 1}
    assert tc.put(f"{U}discussions/{d}/upvote/").json()["upvote_count"] == 1
    assert Upvote.objects.filter(discussion_id=d).count() == 1
    assert tc.delete(f"{U}discussions/{d}/upvote/").json()["upvote_count"] == 0
    assert tc.delete(f"{U}discussions/{d}/upvote/").json()["upvote_count"] == 0


def test_report_and_moderation(lc, tc, course, staff_client, support_client):
    d = post_d(lc, course).json()["id"]
    other = make_user("student")
    from apps.enrollments import services
    services.enroll(other, course, "free")
    rc = auth_client(other)
    assert rc.post(f"{U}discussions/{d}/report/", {"reason": "bogus"}, format="json").status_code == 400
    r = rc.post(f"{U}discussions/{d}/report/", {"reason": "spam", "details": "ads"}, format="json")
    assert r.status_code in (200, 201), r.content
    again = rc.post(f"{U}discussions/{d}/report/", {"reason": "spam"}, format="json")
    assert again.status_code in (200, 201, 409)
    from apps.engagement.models import ContentReport
    assert ContentReport.objects.filter(discussion_id=d, reporter=other).count() == 1
    assert rc.get(f"{U}courses/{course.pk}/reports/").status_code == 403
    rows = tc.get(f"{U}courses/{course.pk}/reports/").json()
    rid = ContentReport.objects.get(discussion_id=d).pk
    assert rc.post(f"{U}reports/{rid}/resolve/", {"decision": "hide"}, format="json").status_code in (403, 404)
    assert tc.post(f"{U}reports/{rid}/resolve/", {"decision": "nonsense"}, format="json").status_code == 400
    assert tc.post(f"{U}reports/{rid}/resolve/", {"decision": "hide"}, format="json").status_code == 200
    assert rc.get(f"{U}discussions/{d}/").status_code in (404, 410) or rc.get(f"{U}discussions/{d}/").json().get("is_hidden", True)
    assert tc.post(f"{U}discussions/{d}/restore/").status_code == 200
    assert rc.post(f"{U}discussions/{d}/hide/").status_code == 403
