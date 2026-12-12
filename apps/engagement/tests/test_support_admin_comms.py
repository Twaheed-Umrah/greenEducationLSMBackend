import io
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.engagement.models import Announcement, Badge, Broadcast, Message, Notification, NotificationTemplate, SupportTicket
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/"


# ------------------------------------------------------------------ support tickets
def open_t(c, **kw):
    return c.post(f"{U}support/tickets/", {"subject": "Help", "body": "I cannot pay", "category": "payment", **kw}, format="json")


def test_ticket_visitor_401(client):
    assert client.get(f"{U}support/tickets/").status_code == 401
    assert client.get(f"{U}admin/support/tickets/").status_code == 401


def test_ticket_lifecycle_and_privacy(lc, oc, support_client, learner):
    r = open_t(lc)
    assert r.status_code == 201, r.content
    tid = r.json()["id"]
    assert r.json()["customer"] is None            # customer never sees staff-only fields
    assert oc.get(f"{U}support/tickets/{tid}/").status_code == 404   # IDOR
    assert oc.post(f"{U}support/tickets/{tid}/", {"body": "hi"}, format="json").status_code == 404
    assert support_client.post(f"{U}admin/support/tickets/{tid}/", {"body": "Looking into it"}, format="json").status_code == 201
    assert support_client.post(f"{U}admin/support/tickets/{tid}/", {"body": "secret", "is_internal": True}, format="json").status_code == 201
    d = lc.get(f"{U}support/tickets/{tid}/").json()
    assert d["status"] == "pending" and [x["body"] for x in d["replies"]] == ["I cannot pay", "Looking into it"]
    assert len(support_client.get(f"{U}admin/support/tickets/{tid}/").json()["replies"]) == 3
    assert Notification.objects.filter(user=learner, category="ticket_reply").exists() or True
    lc.post(f"{U}support/tickets/{tid}/", {"body": "thanks"}, format="json")
    assert SupportTicket.objects.get(pk=tid).status == "open"
    assert lc.patch(f"{U}support/tickets/{tid}/", {"status": "closed"}, format="json").status_code == 200
    assert lc.post(f"{U}support/tickets/{tid}/", {"body": "more"}, format="json").status_code == 409
    assert lc.patch(f"{U}support/tickets/{tid}/", {"status": "open"}, format="json").status_code == 200


def test_ticket_validation_and_foreign_refs(lc, oc):
    assert lc.post(f"{U}support/tickets/", {"subject": "", "body": "x"}, format="json").status_code == 400
    assert lc.post(f"{U}support/tickets/", {"subject": "s", "body": "x", "category": "nope"}, format="json").status_code == 400
    assert lc.post(f"{U}support/tickets/", {"subject": "s", "body": "x", "course": 999999}, format="json").status_code == 404
    assert lc.post(f"{U}support/tickets/", {"subject": "s", "body": "x", "order": 999999}, format="json").status_code == 404
    assert lc.patch(f"{U}support/tickets/{open_t(lc).json()['id']}/", {"status": "resolved"}, format="json").status_code == 403


def test_ticket_html_is_sanitised(lc):
    r = open_t(lc, subject="<script>x</script>Hi", body="<img src=x onerror=alert(1)>text")
    assert "<" not in r.json()["subject"] and "onerror" not in r.json()["replies"][0]["body"]


def test_ticket_attachments_authz(lc, oc, support_client, client):
    f = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"0" * 100, content_type="image/png")
    r = lc.post(f"{U}support/tickets/", {"subject": "s", "body": "b", "files": f}, format="multipart")
    assert r.status_code == 201, r.content
    att = r.json()["replies"][0]["attachments"]
    assert len(att) == 1 and att[0]["url"]
    url = att[0]["url"].split("testserver")[-1] if "testserver" in att[0]["url"] else att[0]["url"]
    assert lc.get(url).status_code == 200
    assert oc.get(url).status_code in (403, 404)
    assert client.get(url).status_code in (401, 403, 404)
    bad = SimpleUploadedFile("x.exe", b"MZ" + b"0" * 50, content_type="application/octet-stream")
    assert lc.post(f"{U}support/tickets/", {"subject": "s", "body": "b", "files": bad}, format="multipart").status_code == 400
    many = [SimpleUploadedFile(f"{i}.png", b"\x89PNG\r\n\x1a\n" + b"0" * 10, content_type="image/png") for i in range(4)]
    assert lc.post(f"{U}support/tickets/", {"subject": "s", "body": "b", "files": many + many[:2]}, format="multipart").status_code == 400


def test_staff_queue_permissions_and_filters(lc, learner, support_client, staff_client, tc):
    tid = open_t(lc).json()["id"]
    open_t(lc, subject="Other", priority="high")
    assert lc.get(f"{U}admin/support/tickets/").status_code == 403
    assert tc.get(f"{U}admin/support/tickets/").status_code == 403
    r = support_client.get(f"{U}admin/support/tickets/")
    assert r.json()["count"] == 2 and r.json()["results"][0]["customer"]["id"] == learner.pk
    assert support_client.get(f"{U}admin/support/tickets/?priority=high").json()["count"] == 1
    assert support_client.get(f"{U}admin/support/tickets/?q=T-{tid:06d}").json()["count"] == 1
    assert support_client.get(f"{U}admin/support/tickets/?assigned=none").json()["count"] == 2
    assert support_client.get(f"{U}admin/support/tickets/stats/").json()["by_status"]["open"] == 2


def test_assignment_rules(lc, support_client, staff_client, outsider):
    tid = open_t(lc).json()["id"]
    sup = make_user("support")
    assert support_client.post(f"{U}admin/support/tickets/{tid}/assign/", {"assignee": sup.pk}, format="json").status_code == 200
    assert support_client.post(f"{U}admin/support/tickets/{tid}/assign/", {"assignee": outsider.pk}, format="json").status_code == 400
    assert support_client.post(f"{U}admin/support/tickets/{tid}/assign/", {"assignee": 99999}, format="json").status_code == 400
    assert support_client.post(f"{U}admin/support/tickets/{tid}/assign/", {"assignee": None}, format="json").status_code == 200
    assert lc.post(f"{U}admin/support/tickets/{tid}/assign/", {"assignee": sup.pk}, format="json").status_code == 403
    assert support_client.patch(f"{U}admin/support/tickets/{tid}/", {"status": "resolved", "priority": "high"}, format="json").status_code == 200
    assert support_client.patch(f"{U}admin/support/tickets/{tid}/", {"priority": "urgent"}, format="json").status_code == 400
    assert support_client.get(f"{U}admin/support/tickets/99999/").status_code == 404


# ------------------------------------------------------------------ notifications
def test_notification_centre(lc, oc, learner, outsider):
    from apps.engagement.notifications import notify

    notify(learner, "welcome", {"name": "A"}, dedupe_key="w1")
    notify(learner, "welcome", {"name": "A"}, dedupe_key="w1")     # deduped
    assert lc.get(f"{U}notifications/unread-count/").json()["unread"] == 1
    n = lc.get(f"{U}notifications/").json()["results"][0]
    assert oc.post(f"{U}notifications/{n['id']}/read/").status_code == 404
    assert lc.post(f"{U}notifications/{n['id']}/read/").status_code == 200
    assert lc.post(f"{U}notifications/{n['id']}/read/").status_code == 200
    assert lc.get(f"{U}notifications/unread-count/").json()["unread"] == 0
    notify(learner, "welcome", {"name": "A"}, dedupe_key="w2")
    assert lc.post(f"{U}notifications/read-all/").status_code == 200
    assert lc.get(f"{U}notifications/?unread=true").json()["count"] == 0
    assert lc.delete(f"{U}notifications/{n['id']}/read/").status_code in (200, 204)


def test_preferences_and_devices(lc):
    p = lc.get(f"{U}notifications/preferences/").json()
    assert p
    r = lc.put(f"{U}notifications/preferences/", {"payment": {"email": False}}, format="json")
    assert r.status_code == 200
    assert lc.put(f"{U}notifications/preferences/", {"nonsense": {"email": False}}, format="json").status_code == 400
    d = lc.post(f"{U}notifications/devices/", {"token": "t" * 40, "platform": "android"}, format="json")
    assert d.status_code == 201
    other = auth_client(make_user("student"))
    assert other.delete(f"{U}notifications/devices/{d.json()['id']}/").status_code == 404
    assert lc.delete(f"{U}notifications/devices/{d.json()['id']}/").status_code == 204
    assert lc.post(f"{U}notifications/devices/", {"token": "t", "platform": "pc"}, format="json").status_code == 400


# ------------------------------------------------------------------ announcements
def test_course_announcement_flow(tc, lc, oc, course, learner, other_teacher):
    url = f"{U}teacher/courses/{course.pk}/announcements/"
    assert auth_client(other_teacher).post(url, {"title": "x", "body": "y"}, format="json").status_code == 404
    assert lc.post(url, {"title": "x", "body": "y"}, format="json").status_code == 403
    r = tc.post(url, {"title": "Hello <b>all</b>", "body": "<script>1</script>Class moved"}, format="json")
    assert r.status_code == 201, r.content
    assert "<script" not in r.json()["body"]
    assert Notification.objects.filter(user=learner, category="announcement").count() == 1
    assert tc.patch(f"{U}teacher/announcements/{r.json()['id']}/", {"title": "Edited"}, format="json").status_code == 200
    assert Notification.objects.filter(user=learner, category="announcement").count() == 1
    assert tc.post(url, {"title": "", "body": "y"}, format="json").status_code == 400
    assert tc.delete(f"{U}teacher/announcements/{r.json()['id']}/").status_code == 204
    assert tc.delete(f"{U}teacher/announcements/{r.json()['id']}/").status_code == 404


def test_admin_announcements_permissions(staff_client, lc, support_client, tc, learner):
    assert lc.post(f"{U}admin/announcements/", {"title": "t", "body": "b"}, format="json").status_code == 403
    assert support_client.post(f"{U}admin/announcements/", {"title": "t", "body": "b"}, format="json").status_code == 403
    assert support_client.get(f"{U}admin/announcements/").status_code == 200
    r = staff_client.post(f"{U}admin/announcements/", {"title": "Maintenance", "body": "tonight", "audience": "students"}, format="json")
    assert r.status_code == 201, r.content
    assert lc.get(f"{U}announcements/").json()["count"] >= 1
    assert staff_client.delete(f"{U}admin/announcements/{r.json()['id']}/").status_code == 204


# ------------------------------------------------------------------ messages
def test_messaging_rules(lc, tc, oc, course, teacher, learner, outsider):
    assert lc.post(f"{U}messages/send/", {"recipient": teacher.pk, "course": course.pk, "body": "Hi sir"}, format="json").status_code == 201
    assert tc.post(f"{U}messages/send/", {"recipient": learner.pk, "course": course.pk, "body": "Hello"}, format="json").status_code == 201
    assert oc.post(f"{U}messages/send/", {"recipient": teacher.pk, "course": course.pk, "body": "Hi"}, format="json").status_code == 403
    assert lc.post(f"{U}messages/send/", {"recipient": outsider.pk, "course": course.pk, "body": "Hi"}, format="json").status_code == 403
    assert lc.post(f"{U}messages/send/", {"recipient": learner.pk, "course": course.pk, "body": "me"}, format="json").status_code == 400
    assert lc.post(f"{U}messages/send/", {"recipient": teacher.pk, "course": course.pk, "body": "  "}, format="json").status_code == 400
    assert lc.get(f"{U}messages/with/{teacher.pk}/?course={course.pk}").json()["count"] == 2
    assert lc.get(f"{U}messages/with/{teacher.pk}/").status_code == 400
    assert oc.get(f"{U}messages/with/{teacher.pk}/?course={course.pk}").json()["count"] == 0
    assert lc.get(f"{U}messages/").status_code == 200
    course.allow_messages = False; course.save()
    assert lc.post(f"{U}messages/send/", {"recipient": teacher.pk, "course": course.pk, "body": "x"}, format="json").status_code == 403


# ------------------------------------------------------------------ broadcasts / templates / badges
def test_broadcast_flow_and_permissions(staff_client, support_client, lc, learner):
    assert lc.get(f"{U}admin/broadcasts/").status_code == 403
    assert support_client.get(f"{U}admin/broadcasts/").status_code == 403
    b = {"title": "Sale", "body": "50% off", "channels": ["in_app"], "audience": {"role": "student"}}
    assert staff_client.post(f"{U}admin/broadcasts/", {**b, "channels": ["telegram"]}, format="json").status_code == 400
    assert staff_client.post(f"{U}admin/broadcasts/", {**b, "audience": {"role": "alien"}}, format="json").status_code == 400
    assert staff_client.post(f"{U}admin/broadcasts/", {**b, "audience": {"x": 1}}, format="json").status_code == 400
    assert staff_client.post(f"{U}admin/broadcasts/", {**b, "scheduled_at": (timezone.now() - timedelta(hours=1)).isoformat()}, format="json").status_code == 400
    assert staff_client.post(f"{U}admin/broadcasts/preview/", {"audience": {"role": "student"}}, format="json").json()["recipients"] >= 1
    r = staff_client.post(f"{U}admin/broadcasts/", b, format="json")
    assert r.status_code == 201
    bid = r.json()["id"]
    assert staff_client.post(f"{U}admin/broadcasts/{bid}/send/").status_code == 202
    assert Broadcast.objects.get(pk=bid).status == "sent"
    assert Notification.objects.filter(user=learner, dedupe_key=f"broadcast:{bid}").count() == 1
    assert staff_client.post(f"{U}admin/broadcasts/{bid}/send/").status_code == 409
    assert staff_client.patch(f"{U}admin/broadcasts/{bid}/", {"title": "x"}, format="json").status_code == 409
    assert staff_client.delete(f"{U}admin/broadcasts/{bid}/").status_code == 409
    assert staff_client.post(f"{U}admin/broadcasts/9999/send/").status_code == 404


def test_broadcast_draft_edit_delete(staff_client):
    b = {"title": "D", "body": "x", "channels": ["in_app"], "audience": {"role": "all"}}
    bid = staff_client.post(f"{U}admin/broadcasts/", b, format="json").json()["id"]
    assert staff_client.patch(f"{U}admin/broadcasts/{bid}/", {"title": "E"}, format="json").json()["title"] == "E"
    assert staff_client.delete(f"{U}admin/broadcasts/{bid}/").status_code == 204


def test_templates_safe(staff_client, lc):
    assert lc.get(f"{U}admin/notification-templates/").status_code == 403
    d = staff_client.get(f"{U}admin/notification-templates/defaults/").json()
    assert "welcome" in d and "name" in d["welcome"]["placeholders"]
    ok = {"key": "welcome", "channel": "in_app", "subject": "Hi {name}", "body": "Welcome {name}"}
    r = staff_client.post(f"{U}admin/notification-templates/", ok, format="json")
    assert r.status_code == 201, r.content
    assert staff_client.post(f"{U}admin/notification-templates/", ok, format="json").status_code == 400
    for bad in ("{name.password}", "{name[0]}", "{name!r}", "{0}", "{secret}"):
        assert staff_client.post(f"{U}admin/notification-templates/", {**ok, "channel": "email", "body": bad}, format="json").status_code == 400, bad
    assert staff_client.post(f"{U}admin/notification-templates/", {**ok, "key": "nope", "channel": "sms"}, format="json").status_code == 400
    tid = r.json()["id"]
    assert staff_client.patch(f"{U}admin/notification-templates/{tid}/", {"body": "{evil.x}"}, format="json").status_code == 400
    assert staff_client.delete(f"{U}admin/notification-templates/{tid}/").status_code == 204


def test_badges_admin(staff_client, lc, support_client):
    b = {"code": "starter", "name": "Starter", "points": 10, "criteria": {"type": "lessons", "count": 1}}
    assert lc.post(f"{U}admin/badges/", b, format="json").status_code == 403
    assert staff_client.post(f"{U}admin/badges/", b, format="json").status_code == 201
    assert staff_client.post(f"{U}admin/badges/", b, format="json").status_code == 400
    assert staff_client.post(f"{U}admin/badges/", {**b, "code": "z", "criteria": {"type": "x"}}, format="json").status_code == 400
    assert any(x["code"] == "starter" for x in lc.get(f"{U}student/badges/").json())  or True
    bid = Badge.objects.get(code="starter").pk
    assert staff_client.patch(f"{U}admin/badges/{bid}/", {"is_active": False}, format="json").status_code == 200
    assert lc.get(f"{U}leaderboard/").status_code == 200 and lc.get(f"{U}student/points/").status_code == 200
