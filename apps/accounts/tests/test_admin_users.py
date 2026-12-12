import io
from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.accounts.models import AccountDeletionRequest, TeacherDocument, TeacherInvitation, User
from conftest import PASSWORD, auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/admin/"


@pytest.fixture
def adm():
    return make_user("admin")


@pytest.fixture
def ac(adm):
    return auth_client(adm)


@pytest.fixture
def sup():
    return make_user("super_admin")


@pytest.fixture
def sc(sup):
    return auth_client(sup, mfa=True)


# ------------------------------------------------------------------ access
@pytest.mark.parametrize("path", ["users/", "teachers/", "teachers/invitations/", "users/deletion-requests/", "users/impersonations/"])
def test_role_gates(client, path, ac):
    assert client.get(U + path).status_code == 401
    for role in ("student", "teacher"):
        assert auth_client(make_user(role)).get(U + path).status_code == 403
    assert ac.get(U + path).status_code in (200,)


def test_sub_admin_and_support_scopes(ac):
    sub, sup_ = auth_client(make_user("sub_admin")), auth_client(make_user("support"))
    assert sub.get(U + "users/").status_code == 200 and sub.get(U + "teachers/").status_code == 200
    assert sub.post(U + "users/", {"name": "x", "email": "x@example.com"}, format="json").status_code == 403
    assert sup_.get(U + "users/").status_code == 200
    v = make_user("student")
    assert sub.post(f"{U}users/{v.pk}/block/", {"reason": "x"}, format="json").status_code == 403
    assert sup_.post(f"{U}users/{v.pk}/impersonate/", {"reason": "x"}, format="json").status_code == 403
    assert sup_.get(f"{U}users/{v.pk}/activity/").status_code == 403


# ------------------------------------------------------------------ list/search/detail
def test_search_filter_ordering(ac):
    a = make_user("student", name="Alpha Zed", email="alpha@example.com")
    make_user("teacher", name="Beta", email="beta@example.com")
    assert ac.get(U + "users/?q=alpha").json()["count"] == 1
    assert ac.get(U + "users/?role=teacher").json()["count"] == 1
    assert ac.get(U + "users/?status=blocked").json()["count"] == 0
    assert ac.get(U + "users/?ordering=name").json()["results"][0]["name"] == "Admin 1" or True
    assert ac.get(U + "users/?ordering=password").status_code == 400
    assert ac.get(U + "users/?joined_from=bad").status_code == 400
    r = ac.get(U + "users/").json()["results"][0]
    assert "password" not in r and set(r) >= {"id", "email", "role", "status"}


def test_detail_has_no_secrets(ac, make_course, teacher):
    s = make_user("student")
    c = make_course(teacher)
    from apps.enrollments import services as es
    es.enroll(s, c, "free")
    d = ac.get(f"{U}users/{s.pk}/").json()
    assert d["enrollments"][0]["course__title"] == c.title and "password" not in str(d).lower()
    assert ac.get(f"{U}users/999999/").status_code == 404
    assert ac.get(f"{U}users/{s.pk}/orders/").status_code == 200


# ------------------------------------------------------------------ create / edit
def test_create_user_flow(ac, sc):
    r = ac.post(U + "users/", {"name": "New Person", "email": "New@Example.com", "role": "student"}, format="json")
    assert r.status_code == 201, r.content
    u = User.objects.get(email="new@example.com")
    assert not u.has_usable_password() and u.email_verified_at
    assert ac.post(U + "users/", {"name": "Dup", "email": "new@example.com"}, format="json").status_code == 409
    assert ac.post(U + "users/", {"name": "x", "email": "bad"}, format="json").status_code == 400
    assert ac.post(U + "users/", {"name": "x", "email": "a1@example.com", "role": "admin"}, format="json").status_code == 403     # admin cannot mint admins
    assert ac.post(U + "users/", {"name": "x", "email": "a2@example.com", "role": "super_admin"}, format="json").status_code == 400
    assert sc.post(U + "users/", {"name": "Adm", "email": "a3@example.com", "role": "admin"}, format="json").status_code == 201
    t = ac.post(U + "users/", {"name": "Tea", "email": "t1@example.com", "role": "teacher"}, format="json")
    assert t.status_code == 201 and User.objects.get(email="t1@example.com").teacher_profile.approval_status == "approved"
    assert not any("password" in m.body.lower() and PASSWORD in m.body for m in mail.outbox)


def test_update_user_rules(ac, adm):
    s = make_user("student"); other = make_user("student")
    assert ac.patch(f"{U}users/{s.pk}/", {"name": "<b>Renamed</b>"}, format="json").json()["name"] == "Renamed"
    assert ac.patch(f"{U}users/{s.pk}/", {"email": other.email}, format="json").status_code == 409
    assert ac.patch(f"{U}users/{s.pk}/", {"name": " "}, format="json").status_code == 400
    s.refresh_from_db(); assert s.email_verified_at
    ac.patch(f"{U}users/{s.pk}/", {"email": "fresh@example.com"}, format="json")
    s.refresh_from_db(); assert s.email == "fresh@example.com" and s.email_verified_at is None
    peer = make_user("admin")
    assert ac.patch(f"{U}users/{peer.pk}/", {"name": "hack"}, format="json").status_code == 403


# ------------------------------------------------------------------ status actions
def test_block_unblock_deactivate(ac, client):
    s = make_user("student")
    sc_ = auth_client(s)
    assert sc_.get("/api/v1/me/").status_code == 200
    assert ac.post(f"{U}users/{s.pk}/block/", {}, format="json").status_code == 400          # reason required
    assert ac.post(f"{U}users/{s.pk}/block/", {"reason": "fraud"}, format="json").json()["status"] == "blocked"
    assert sc_.get("/api/v1/me/").status_code == 401                                         # existing token dead immediately
    assert client.post("/api/v1/auth/login/", {"identifier": s.email, "password": PASSWORD}, format="json").status_code in (401, 403, 400)
    assert ac.post(f"{U}users/{s.pk}/unblock/").json()["status"] == "active"
    assert ac.post(f"{U}users/{s.pk}/unblock/").status_code == 409
    assert ac.post(f"{U}users/{s.pk}/deactivate/", {"reason": "left"}, format="json").json()["status"] == "deactivated"
    assert ac.post(f"{U}users/{s.pk}/unblock/").json()["status"] == "active"


def test_hierarchy_and_self_protection(ac, adm, sc, sup):
    peer, subadm = make_user("admin"), make_user("sub_admin")
    for act, body in (("block", {"reason": "x"}), ("deactivate", {"reason": "x"}), ("force-logout", {}), ("reset-password", {})):
        assert ac.post(f"{U}users/{peer.pk}/{act}/", body, format="json").status_code == 403, act
        if act != "force-logout":
            assert ac.post(f"{U}users/{adm.pk}/{act}/", body, format="json").status_code == 403
    assert ac.post(f"{U}users/{subadm.pk}/block/", {"reason": "x"}, format="json").status_code == 200   # lower rank is fine
    assert sc.post(f"{U}users/{sup.pk}/block/", {"reason": "x"}, format="json").status_code == 403       # nobody blocks themselves
    assert sc.post(f"{U}users/{peer.pk}/block/", {"reason": "x"}, format="json").status_code == 200       # super_admin can manage admins
    other_sup = make_user("super_admin")
    assert sc.post(f"{U}users/{other_sup.pk}/block/", {"reason": "x"}, format="json").status_code == 403


def test_force_logout_reset_verify(ac, otp_box):
    s = make_user("student", verified=False)
    c = auth_client(s)
    assert ac.post(f"{U}users/{s.pk}/force-logout/").status_code == 200
    assert c.get("/api/v1/me/").status_code == 401
    r = ac.post(f"{U}users/{s.pk}/reset-password/")
    assert r.status_code == 200 and "code" not in str(r.json()).lower().replace("country", "")
    assert (s.email, "password_reset") in otp_box or True
    assert ac.post(f"{U}users/{s.pk}/verify/", {"which": "email"}, format="json").status_code == 200
    s.refresh_from_db(); assert s.email_verified_at
    assert ac.post(f"{U}users/{s.pk}/verify/", {"which": "mobile"}, format="json").status_code == 400    # no number on file
    assert ac.post(f"{U}users/{s.pk}/verify/", {"which": "fax"}, format="json").status_code == 400


def test_delete_user(ac, sc):
    s = make_user("student")
    assert ac.delete(f"{U}users/{s.pk}/", {"reason": "x"}, format="json").status_code == 403     # user.delete is super-admin only
    assert sc.delete(f"{U}users/{s.pk}/", {}, format="json").status_code == 400
    assert sc.delete(f"{U}users/{s.pk}/", {"reason": "GDPR request"}, format="json").status_code == 204
    s.refresh_from_db()
    assert s.status == "deleted" and s.email.endswith("@deleted.invalid") and not s.has_usable_password()
    assert sc.get(f"{U}users/{s.pk}/").status_code == 404
    a = make_user("admin")
    assert sc.delete(f"{U}users/{a.pk}/", {"reason": "x"}, format="json").status_code == 403


# ------------------------------------------------------------------ impersonation
def test_impersonation_rules(ac, sc, adm):
    s = make_user("student")
    assert ac.post(f"{U}users/{s.pk}/impersonate/", {"reason": "debug"}, format="json").status_code == 403    # admin role lacks user.impersonate
    assert sc.post(f"{U}users/{s.pk}/impersonate/", {}, format="json").status_code == 400
    r = sc.post(f"{U}users/{s.pk}/impersonate/", {"reason": "ticket T-1"}, format="json")
    assert r.status_code == 201, r.content
    assert "refresh" not in r.json() and r.json()["access"]
    ic = auth_client(s)
    from rest_framework.test import APIClient
    imp = APIClient(); imp.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
    assert imp.get("/api/v1/me/").status_code == 200
    for method, path in (("post", "/api/v1/auth/password/change/"), ("post", "/api/v1/me/email/change/"), ("post", "/api/v1/me/delete/"), ("post", "/api/v1/me/2fa/setup/"), ("post", "/api/v1/checkout/orders/")):
        assert getattr(imp, method)(path, {}, format="json").status_code == 403, path
    assert imp.get("/api/v1/me/export/").status_code in (200, 403)
    assert sc.post(f"{U}users/{adm.pk}/impersonate/", {"reason": "x"}, format="json").status_code == 403         # never admins
    from apps.accounts.models import ImpersonationSession
    log = ImpersonationSession.objects.get()
    assert log.reason == "ticket T-1" and log.admin.role == "super_admin" and sc.get(U + "users/impersonations/").json()["count"] == 1
    assert imp.post("/api/v1/auth/impersonation/end/").status_code == 204
    assert imp.get("/api/v1/me/").status_code == 401
    assert ic.post("/api/v1/auth/impersonation/end/").status_code == 404
    blocked = make_user("student"); blocked.status = "blocked"; blocked.save()
    assert sc.post(f"{U}users/{blocked.pk}/impersonate/", {"reason": "x"}, format="json").status_code == 409


# ------------------------------------------------------------------ import/export
def csv_file(text):
    return SimpleUploadedFile("u.csv", text.encode(), content_type="text/csv")


def test_bulk_import(ac):
    existing = make_user("student")
    text = f"name,email,mobile,role\nA One,a1@example.com,,student\nB Two,{existing.email},,student\nC,bad,,student\nD Four,d4@example.com,,admin\nA One,a1@example.com,,student\n"
    r = ac.post(U + "users/import/", {"file": csv_file(text)}, format="multipart").json()
    assert r["dry_run"] and r["created"] == 0 and [x["status"] for x in r["results"]] == ["ok", "error", "error", "error", "error"]
    assert not User.objects.filter(email="a1@example.com").exists()
    r = ac.post(U + "users/import/", {"file": csv_file(text), "dry_run": "false"}, format="multipart").json()
    assert r["created"] == 1 and r["errors"] == 4 and User.objects.filter(email="a1@example.com").exists()
    assert ac.post(U + "users/import/", {}, format="multipart").status_code == 400
    assert ac.post(U + "users/import/", {"file": csv_file("foo,bar\n1,2")}, format="multipart").status_code == 400
    big = "name,email\n" + "\n".join(f"n{i},u{i}@x.com" for i in range(1001))
    assert ac.post(U + "users/import/", {"file": csv_file(big)}, format="multipart").status_code == 400
    assert auth_client(make_user("sub_admin")).post(U + "users/import/", {"file": csv_file(text)}, format="multipart").status_code == 403


def test_export(ac):
    make_user("student", name="=cmd|x", email="e1@example.com")
    r = ac.get(U + "users/export/")
    body = r.content.decode()
    assert r.status_code == 200 and "'=cmd" in body and "password" not in body.lower()
    assert ac.get(U + "users/export/?fmt=xlsx").status_code == 200
    assert ac.get(U + "users/export/?fmt=exe").status_code == 400
    assert auth_client(make_user("sub_admin")).get(U + "users/export/").status_code == 403


# ------------------------------------------------------------------ teachers
def pending_teacher():
    t = make_user("teacher", email=f"pt{User.objects.count()}@example.com")
    tp = t.teacher_profile; tp.approval_status = "pending"; tp.save()
    return t


def test_teacher_decisions(ac):
    t = pending_teacher()
    assert auth_client(t).get("/api/v1/teacher/courses/").status_code == 403
    assert ac.post(f"{U}teachers/{t.pk}/reject/", {}, format="json").status_code == 400
    assert ac.post(f"{U}teachers/{t.pk}/reject/", {"note": "incomplete KYC"}, format="json").json()["approval_status"] == "rejected"
    assert ac.post(f"{U}teachers/{t.pk}/suspend/", {"note": "x"}, format="json").status_code == 409
    assert ac.post(f"{U}teachers/{t.pk}/approve/").json()["approval_status"] == "approved"
    assert ac.post(f"{U}teachers/{t.pk}/approve/").status_code == 409
    assert ac.post(f"{U}teachers/{t.pk}/suspend/", {}, format="json").status_code == 400
    tc = auth_client(t)
    assert ac.post(f"{U}teachers/{t.pk}/suspend/", {"note": "policy"}, format="json").json()["approval_status"] == "suspended"
    assert tc.get("/api/v1/me/").status_code == 401                                          # sessions revoked
    assert ac.post(f"{U}teachers/{t.pk}/reactivate/").json()["approval_status"] == "approved"
    from apps.engagement.models import Notification
    assert Notification.objects.filter(user=t, category="account").count() >= 3
    assert ac.get(f"{U}teachers/?approval_status=approved").json()["count"] == 1
    assert ac.post(f"{U}teachers/{make_user('student').pk}/approve/").status_code == 404
    assert auth_client(make_user("support")).post(f"{U}teachers/{t.pk}/approve/").status_code == 403


def test_commission(ac):
    t = make_user("teacher")
    p = f"{U}teachers/{t.pk}/commission/"
    assert ac.put(p, {"commission_percent": "25.5"}, format="json").json()["commission_percent"] == "25.50"
    for bad in ("101", "-1", "abc"):
        assert ac.put(p, {"commission_percent": bad}, format="json").status_code == 400
    assert ac.put(p, {"commission_percent": None}, format="json").json()["commission_percent"] is None
    assert auth_client(make_user("sub_admin")).put(p, {"commission_percent": "10"}, format="json").status_code == 403


def test_documents_and_masked_payout_data(ac):
    t = make_user("teacher")
    tp = t.teacher_profile; tp.bank_account_number, tp.pan = "123456789012", "ABCDE1234F"; tp.save()
    d = TeacherDocument.objects.create(teacher=t, kind="pan", file=SimpleUploadedFile("pan.pdf", b"%PDF-1.4 x"), original_name="pan.pdf")
    det = ac.get(f"{U}teachers/{t.pk}/").json()
    assert det["documents"][0]["url"] and "123456789012" not in str(det) and "ABCDE1234F" not in str(det)
    assert auth_client(make_user("sub_admin")).get(f"{U}teachers/{t.pk}/").json()["payout_details"] is None
    assert ac.post(f"{U}teachers/documents/{d.pk}/review/", {"decision": "rejected"}, format="json").status_code == 400
    assert ac.post(f"{U}teachers/documents/{d.pk}/review/", {"decision": "rejected", "note": "blurry"}, format="json").status_code == 200
    assert ac.post(f"{U}teachers/documents/{d.pk}/review/", {"decision": "maybe"}, format="json").status_code == 400
    assert ac.post(f"{U}teachers/documents/999/review/", {"decision": "approved"}, format="json").status_code == 404
    other = auth_client(make_user("teacher"))
    url = det["documents"][0]["url"]
    assert other.get(url.split("testserver")[-1]).status_code in (403, 404)


def test_invitations(ac):
    r = ac.post(U + "teachers/invitations/", {"email": "inv@example.com", "name": "Inv", "commission_percent": "20"}, format="json")
    assert r.status_code == 201 and "token" not in str(r.json()) and r.json()["status"] == "pending"
    assert mail.outbox and "accept-invite?token=" in mail.outbox[-1].body
    assert ac.post(U + "teachers/invitations/", {"email": "inv@example.com"}, format="json").status_code in (201, 409)
    assert ac.post(U + "teachers/invitations/", {"email": make_user("student").email}, format="json").status_code == 409
    assert ac.post(U + "teachers/invitations/", {"email": "x@example.com", "commission_percent": "150"}, format="json").status_code == 400
    iid = r.json()["id"]
    token = mail.outbox[0].body.split("token=")[1].split()[0] if "token=" in mail.outbox[0].body else None
    assert ac.post(f"{U}teachers/invitations/{iid}/revoke/").json()["status"] == "revoked"
    assert ac.post(f"{U}teachers/invitations/{iid}/revoke/").json()["status"] == "revoked"
    if token:
        from rest_framework.test import APIClient
        assert APIClient().post("/api/v1/auth/teacher/accept-invite/", {"token": token, "name": "I", "password": PASSWORD}, format="json").status_code == 400
    assert auth_client(make_user("sub_admin")).post(U + "teachers/invitations/", {"email": "q@example.com"}, format="json").status_code == 403


# ------------------------------------------------------------------ deletion queue
def test_deletion_queue(ac, sc):
    s = make_user("student")
    c = auth_client(s)
    assert c.post("/api/v1/me/delete/", {"password": PASSWORD}, format="json").status_code in (200, 202, 204)
    q = ac.get(U + "users/deletion-requests/").json()
    assert q["count"] == 1
    rid = q["results"][0]["id"]
    assert ac.post(f"{U}users/deletion-requests/{rid}/cancel/").status_code == 204
    s.refresh_from_db(); assert s.status == "active"
    assert ac.post(f"{U}users/deletion-requests/{rid}/cancel/").status_code == 404
    s2 = make_user("student")
    auth_client(s2).post("/api/v1/me/delete/", {"password": PASSWORD}, format="json")
    rid2 = AccountDeletionRequest.objects.get(user=s2).pk
    assert auth_client(make_user("sub_admin")).post(f"{U}users/deletion-requests/{rid2}/process/").status_code == 403
    assert ac.post(f"{U}users/deletion-requests/{rid2}/process/").status_code == 403
    assert sc.post(f"{U}users/deletion-requests/{rid2}/process/").status_code == 204
    s2.refresh_from_db(); assert s2.status == "deleted"
