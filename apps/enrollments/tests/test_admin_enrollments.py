from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.enrollments import services
from apps.enrollments.models import Enrollment
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/admin/enrollments/"


@pytest.fixture
def ac():
    return auth_client(make_user("admin"))


def test_gates(client, ac, course):
    assert client.get(U).status_code == 401
    for role in ("student", "teacher"):
        assert auth_client(make_user(role)).get(U).status_code == 403
    assert auth_client(make_user("sub_admin")).get(U).status_code == 200
    assert auth_client(make_user("sub_admin")).post(U, {"user": 1, "course": course.pk, "reason": "x"}, format="json").status_code == 403


def test_manual_enroll_idempotent_validation(ac, course):
    s = make_user("student")
    assert ac.post(U, {"user": s.pk, "course": course.pk}, format="json").status_code == 400                      # reason required
    assert ac.post(U, {"user": 999999, "course": course.pk, "reason": "x"}, format="json").status_code == 404
    assert ac.post(U, {"user": s.pk, "course": 999999, "reason": "x"}, format="json").status_code == 404
    assert ac.post(U, {"user": s.pk, "course": course.pk, "reason": "x", "expires_at": "garbage"}, format="json").status_code == 400
    r = ac.post(U, {"user": s.pk, "course": course.slug, "reason": "scholarship"}, format="json")
    assert r.status_code == 201
    assert ac.post(U, {"user": s.email, "course": course.pk, "reason": "again"}, format="json").status_code == 200
    assert Enrollment.objects.filter(user=s, course=course).count() == 1
    d = ac.get(f"{U}{r.json()['id']}/").json()
    assert d["events"]


def test_list_filters(ac, course):
    s = make_user("student", email="filter@example.com")
    services.enroll(s, course, "free")
    assert ac.get(f"{U}?q=filter@").json()["count"] == 1
    assert ac.get(f"{U}?course={course.pk}&status=active").json()["count"] == 1
    assert ac.get(f"{U}?status=revoked").json()["count"] == 0
    assert ac.get(f"{U}?expiring_before=bad").status_code == 400
    assert ac.get(f"{U}99999/").status_code == 404


def test_extend_revoke_transfer(ac, course, enrolled, enr):
    r = ac.post(f"{U}{enr.pk}/extend/", {"days": 30, "reason": "support"}, format="json")
    assert r.status_code == 200 and r.json()["expires_at"]
    assert ac.post(f"{U}{enr.pk}/extend/", {"days": 0}, format="json").status_code == 400
    assert ac.post(f"{U}{enr.pk}/extend/", {"days": "abc"}, format="json").status_code == 400
    assert ac.post(f"{U}{enr.pk}/extend/", {"until": "nope"}, format="json").status_code == 400
    to = make_user("student")
    t = ac.post(f"{U}{enr.pk}/transfer/", {"to_user": to.pk, "reason": "wrong account"}, format="json")
    assert t.status_code == 201 and t.json()["user_id"] == to.pk
    assert ac.post(f"{U}{enr.pk}/transfer/", {"to_user": to.pk, "reason": "again"}, format="json").status_code in (400, 409)
    new = t.json()["id"]
    assert ac.post(f"{U}{new}/revoke/", {}, format="json").status_code == 400
    assert ac.post(f"{U}{new}/revoke/", {"reason": "chargeback"}, format="json").status_code == 200
    assert not services.has_access(to, course)
    assert auth_client(make_user("sub_admin")).post(f"{U}{new}/revoke/", {"reason": "x"}, format="json").status_code == 403


def csv_file(t, name="e.csv"):
    return SimpleUploadedFile(name, t.encode(), content_type="text/csv")


def test_bulk_enroll(ac, course):
    a, b = make_user("student"), make_user("student")
    text = f"email,course\n{a.email},{course.pk}\n{b.email},{course.slug}\nnobody@example.com,{course.pk}\n{a.email},999999\n"
    r = ac.post(U + "bulk/", {"file": csv_file(text), "dry_run": "true"}, format="multipart").json()
    assert r["dry_run"] and r["enrolled"] == 2 and r["error"] == 2 and not Enrollment.objects.filter(user=a).exists()
    r = ac.post(U + "bulk/", {"file": csv_file(text)}, format="multipart").json()
    assert r["enrolled"] == 2 and Enrollment.objects.filter(course=course).count() == 2
    r = ac.post(U + "bulk/", {"file": csv_file(text)}, format="multipart").json()
    assert r["already_enrolled"] == 2 and r["enrolled"] == 0
    assert ac.post(U + "bulk/", {}, format="multipart").status_code == 400
    assert ac.post(U + "bulk/", {"file": csv_file("a,b\n1,2")}, format="multipart").status_code == 400
    assert ac.post(U + "bulk/", {"file": csv_file(text, "e.txt")}, format="multipart").status_code == 400
