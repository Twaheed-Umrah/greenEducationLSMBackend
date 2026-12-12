import pytest
from django.utils import timezone

from apps.accounts import services
from apps.accounts.models import LoginHistory, OTPCode, TeacherProfile, User, UserSession
from conftest import PASSWORD, auth_client, make_user

API = "/api/v1"
REG = {"name": "Asha Rao", "email": "asha@example.com", "password": PASSWORD, "accept_terms": True, "accept_privacy": True}


def register(client, **over):
    return client.post(f"{API}/auth/register/", {**REG, **over}, format="json")


def test_register_verify_login_flow(client, otp_box):
    r = register(client)
    assert r.status_code == 201
    assert not User.objects.get(email="asha@example.com").email_verified_at
    # cannot log in before verifying
    r = client.post(f"{API}/auth/login/", {"identifier": "asha@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "email_not_verified"
    code = otp_box[("asha@example.com", "email_verify")]
    assert client.post(f"{API}/auth/verify-email/", {"email": "asha@example.com", "code": code}, format="json").status_code == 200
    r = client.post(f"{API}/auth/login/", {"identifier": "ASHA@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 200 and {"access", "refresh", "user"} <= set(r.json())
    me = auth_client(User.objects.get(email="asha@example.com")).get(f"{API}/me/")
    assert me.status_code == 200 and me.json()["role"] == "student" and "password" not in me.content.decode()


def test_duplicate_registration_is_indistinguishable(client, otp_box):
    a = register(client)
    b = register(client)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert User.objects.filter(email="asha@example.com").count() == 1


def test_registration_requires_consent_and_strong_password(client):
    assert register(client, accept_terms=False).status_code == 400
    assert register(client, password="12345").status_code == 400
    assert register(client, email="digits@example.com", password="123456").status_code == 201
    assert not User.objects.filter(email="asha@example.com").exists()


def test_cannot_self_register_as_admin(client):
    assert register(client, role="admin").status_code == 400
    assert not User.objects.filter(role="admin").exists()


def test_teacher_application_is_pending(client, otp_box):
    r = register(client, role="teacher", email="t@example.com", teacher={"headline": "Python coach", "experience_years": 5})
    assert r.status_code == 201
    u = User.objects.get(email="t@example.com")
    assert u.role == "teacher" and u.teacher_profile.approval_status == "pending"


def test_login_failures_and_unknown_user_look_the_same(client):
    make_user("student", email="s@example.com")
    bad = client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": "Wrong-pass-1!"}, format="json")
    unknown = client.post(f"{API}/auth/login/", {"identifier": "nobody@example.com", "password": "Wrong-pass-1!"}, format="json")
    assert bad.status_code == unknown.status_code == 401
    assert bad.json()["error"]["message"] == unknown.json()["error"]["message"]


def test_lockout_after_repeated_failures(client, settings):
    settings.LOGIN_FAILURES_BEFORE_CAPTCHA = 99
    make_user("student", email="s@example.com")
    for _ in range(settings.LOGIN_FAILURES_BEFORE_LOCKOUT):
        client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": "Wrong-pass-1!"}, format="json")
    r = client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 429 and r.json()["error"]["code"] == "account_locked"


def test_captcha_gate_fails_closed_when_unconfigured(client, settings):
    make_user("student", email="s@example.com")
    for _ in range(settings.LOGIN_FAILURES_BEFORE_CAPTCHA):
        client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": "Wrong-pass-1!"}, format="json")
    r = client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 429 and r.json()["error"]["code"] == "captcha_required"


def test_blocked_user_cannot_login_or_use_existing_token(client):
    u = make_user("student", email="s@example.com")
    c = auth_client(u)
    assert c.get(f"{API}/me/").status_code == 200
    User.objects.filter(pk=u.pk).update(status="blocked")
    assert c.get(f"{API}/me/").status_code == 401
    r = client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "account_blocked"


def test_refresh_rotation_and_reuse_detection(client):
    u = make_user("student")
    c = auth_client(u)
    first = c.tokens["refresh"]
    r = client.post(f"{API}/auth/refresh/", {"refresh": first}, format="json")
    assert r.status_code == 200
    second = r.json()["refresh"]
    assert second != first
    # replaying the OLD token is treated as theft: whole session revoked
    assert client.post(f"{API}/auth/refresh/", {"refresh": first}, format="json").status_code == 401
    assert client.post(f"{API}/auth/refresh/", {"refresh": second}, format="json").status_code == 401
    assert UserSession.objects.get(pk=c.tokens["session_id"]).revoked_at is not None
    assert c.get(f"{API}/me/").status_code == 401


def test_logout_invalidates_access_token_immediately():
    u = make_user("student")
    c = auth_client(u)
    assert c.post(f"{API}/auth/logout/").status_code == 200
    assert c.get(f"{API}/me/").status_code == 401


def test_password_change_logs_out_other_sessions_only():
    u = make_user("student")
    a, b = auth_client(u), auth_client(u)
    r = a.post(f"{API}/auth/password/change/", {"current_password": PASSWORD, "new_password": "N3w-Strong-Pass!7"}, format="json")
    assert r.status_code == 200
    assert a.get(f"{API}/me/").status_code == 200
    assert b.get(f"{API}/me/").status_code == 401
    assert a.post(f"{API}/auth/password/change/", {"current_password": "bad", "new_password": "N3w-Strong-Pass!8"}, format="json").status_code == 400


def test_password_reset_flow_and_anti_enumeration(client, otp_box):
    u = make_user("student", email="s@example.com")
    r1 = client.post(f"{API}/auth/password/forgot/", {"email": "s@example.com"}, format="json")
    r2 = client.post(f"{API}/auth/password/forgot/", {"email": "ghost@example.com"}, format="json")
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
    code = otp_box[("s@example.com", "password_reset")]
    old = auth_client(u)
    r = client.post(f"{API}/auth/password/reset/", {"email": "s@example.com", "code": code, "new_password": "Brand-New-Pass#42"}, format="json")
    assert r.status_code == 200
    assert old.get(f"{API}/me/").status_code == 401           # existing sessions die on reset
    assert client.post(f"{API}/auth/login/", {"identifier": "s@example.com", "password": "Brand-New-Pass#42"}, format="json").status_code == 200
    # the code is single-use
    assert client.post(f"{API}/auth/password/reset/", {"email": "s@example.com", "code": code, "new_password": "Another-Pass#43"}, format="json").status_code == 400


def test_otp_attempt_limit_and_expiry(otp_box, settings):
    u = make_user("student", email="s@example.com", verified=False)
    services.issue_otp(target=u.email, channel="email", purpose="email_verify", user=u)
    good = otp_box[("s@example.com", "email_verify")]
    for _ in range(settings.OTP_MAX_ATTEMPTS):
        with pytest.raises(services.ServiceError):
            services.verify_otp(target=u.email, purpose="email_verify", code="000000" if good != "000000" else "111111")
    with pytest.raises(services.ServiceError) as e:
        services.verify_otp(target=u.email, purpose="email_verify", code=good)  # even the right code is dead now
    assert e.value.code in ("otp_attempts_exceeded", "invalid_otp")
    OTPCode.objects.update(used_at=None, attempts=0, expires_at=timezone.now() - timezone.timedelta(seconds=1))
    with pytest.raises(services.ServiceError):
        services.verify_otp(target=u.email, purpose="email_verify", code=good)


def test_otp_is_purpose_bound(otp_box):
    u = make_user("student", email="s@example.com", verified=False)
    services.issue_otp(target=u.email, channel="email", purpose="email_verify", user=u)
    code = otp_box[("s@example.com", "email_verify")]
    with pytest.raises(services.ServiceError):
        services.verify_otp(target=u.email, purpose="password_reset", code=code)


def test_otp_login(client, otp_box):
    make_user("student", email="s@example.com")
    assert client.post(f"{API}/auth/login/otp/request/", {"identifier": "s@example.com"}, format="json").status_code == 200
    code = otp_box[("s@example.com", "login")]
    r = client.post(f"{API}/auth/login/otp/verify/", {"identifier": "s@example.com", "code": code}, format="json")
    assert r.status_code == 200 and "access" in r.json()
    assert client.post(f"{API}/auth/login/otp/verify/", {"identifier": "s@example.com", "code": code}, format="json").status_code == 400
    # unknown accounts get the same response and never get a code
    assert client.post(f"{API}/auth/login/otp/request/", {"identifier": "ghost@example.com"}, format="json").status_code == 200
    assert ("ghost@example.com", "login") not in otp_box


def test_two_factor_enrol_login_and_backup_code(client):
    import pyotp

    u = make_user("student", email="s@example.com")
    c = auth_client(u)
    setup = c.post(f"{API}/me/2fa/setup/").json()
    totp = pyotp.TOTP(setup["secret"])
    r = c.post(f"{API}/me/2fa/confirm/", {"code": totp.now()}, format="json")
    assert r.status_code == 200 and len(r.json()["backup_codes"]) == 8
    backup = r.json()["backup_codes"][0]
    body = {"identifier": "s@example.com", "password": PASSWORD}
    assert client.post(f"{API}/auth/login/", body, format="json").json()["error"]["code"] == "mfa_required"
    assert client.post(f"{API}/auth/login/", {**body, "totp_code": "000000"}, format="json").status_code == 401
    assert client.post(f"{API}/auth/login/", {**body, "totp_code": totp.now()}, format="json").status_code == 200
    assert client.post(f"{API}/auth/login/", {**body, "totp_code": backup}, format="json").status_code == 200
    assert client.post(f"{API}/auth/login/", {**body, "totp_code": backup}, format="json").status_code == 401  # single use


def test_super_admin_needs_mfa_for_privileged_actions():
    sa = make_user("super_admin")
    assert auth_client(sa, mfa=False).get(f"{API}/admin/roles/").status_code == 403
    assert auth_client(sa, mfa=True).get(f"{API}/admin/roles/").status_code == 200


def test_sessions_list_and_revoke():
    u = make_user("student")
    a, b = auth_client(u), auth_client(u)
    rows = a.get(f"{API}/me/sessions/").json()
    assert len(rows) == 2 and sum(1 for r in rows if r["current"]) == 1
    other = next(r for r in rows if not r["current"])
    assert a.delete(f"{API}/me/sessions/{other['id']}/").status_code == 204
    assert b.get(f"{API}/me/").status_code == 401
    # another user's session id looks like it does not exist
    v = auth_client(make_user("student"))
    mine = a.get(f"{API}/me/sessions/").json()[0]["id"]
    assert v.delete(f"{API}/me/sessions/{mine}/").status_code == 404


def test_concurrent_session_cap(settings):
    settings.MAX_ACTIVE_SESSIONS = 2
    u = make_user("student")
    clients = [auth_client(u) for _ in range(3)]
    assert clients[0].get(f"{API}/me/").status_code == 401   # oldest evicted
    assert clients[2].get(f"{API}/me/").status_code == 200


def test_profile_update_validates_and_sanitises():
    u = make_user("student")
    c = auth_client(u)
    r = c.patch(f"{API}/me/profile/", {"name": "<b>Neo</b>", "country": "in", "notification_preferences": {"payment": {"sms": True}}}, format="json")
    assert r.status_code == 200 and r.json()["name"] == "Neo" and r.json()["country"] == "IN"
    assert c.patch(f"{API}/me/profile/", {"notification_preferences": {"nope": {"email": True}}}, format="json").status_code == 400
    assert c.patch(f"{API}/me/profile/", {"notification_preferences": {"payment": {"in_app": False}}}, format="json").status_code == 400
    assert c.patch(f"{API}/me/profile/", {"timezone": "Mars/Olympus"}, format="json").status_code == 400


def test_cannot_escalate_role_through_profile_or_me():
    u = make_user("student")
    c = auth_client(u)
    c.patch(f"{API}/me/profile/", {"role": "super_admin", "status": "active", "is_staff": True}, format="json")
    u.refresh_from_db()
    assert u.role == "student" and not u.is_staff


def test_teacher_bank_details_masked_encrypted_and_audited():
    from apps.common.models import AuditLog

    t = make_user("teacher")
    c = auth_client(t)
    r = c.patch(f"{API}/teacher/profile/", {"bank_account_number": "123456789012", "bank_ifsc": "hdfc0001234", "pan": "abcde1234f"}, format="json")
    assert r.status_code == 200
    body = r.content.decode()
    assert "123456789012" not in body and "ABCDE1234F" not in body and r.json()["bank"]["account_last4"] == "9012"
    tp = TeacherProfile.objects.get(user=t)
    assert tp.bank_ifsc == "HDFC0001234"
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("select bank_account_number, pan from accounts_teacherprofile where id=%s", [tp.pk])
        raw = cur.fetchone()
    assert "123456789012" not in raw[0] and "ABCDE1234F" not in raw[1]   # ciphertext at rest
    assert AuditLog.objects.filter(action="teacher.payout_details_updated").exists()
    assert "123456789012" not in str(AuditLog.objects.filter(action="teacher.payout_details_updated").first().metadata)
    assert c.patch(f"{API}/teacher/profile/", {"pan": "bad"}, format="json").status_code == 400


def test_student_cannot_use_teacher_profile_api():
    assert auth_client(make_user("student")).get(f"{API}/teacher/profile/").status_code == 403


def test_teacher_document_upload_validates_content():
    from django.core.files.uploadedfile import SimpleUploadedFile

    c = auth_client(make_user("teacher"))
    ok = SimpleUploadedFile("id.pdf", b"%PDF-1.4 test", content_type="application/pdf")
    assert c.post(f"{API}/teacher/documents/", {"kind": "id_proof", "file": ok}, format="multipart").status_code == 201
    fake = SimpleUploadedFile("id.pdf", b"MZ not a pdf", content_type="application/pdf")
    assert c.post(f"{API}/teacher/documents/", {"kind": "id_proof", "file": fake}, format="multipart").status_code == 400
    exe = SimpleUploadedFile("x.exe", b"MZ", content_type="application/octet-stream")
    assert c.post(f"{API}/teacher/documents/", {"kind": "other", "file": exe}, format="multipart").status_code == 400


def test_public_teacher_page_only_for_approved(client):
    t = make_user("teacher")
    TeacherProfile.objects.filter(user=t).update(slug="jane", headline="Hi")
    assert client.get(f"{API}/teachers/jane/").status_code == 200
    TeacherProfile.objects.filter(user=t).update(approval_status="suspended")
    assert client.get(f"{API}/teachers/jane/").status_code == 404


def test_account_deletion_grace_and_anonymise():
    u = make_user("student", email="del@example.com")
    c = auth_client(u)
    assert c.post(f"{API}/me/delete/", {"password": "wrong"}, format="json").status_code in (400, 401)
    assert c.post(f"{API}/me/delete/", {"password": PASSWORD}, format="json").status_code == 200
    u.refresh_from_db()
    assert u.status == "pending_deletion"
    services.anonymise_user(u)
    u.refresh_from_db()
    assert u.email.endswith("@deleted.invalid") and u.name == "Deleted user" and not u.has_usable_password()


def test_data_export_contains_own_data_only():
    u = make_user("student", email="me@example.com")
    other = make_user("student", email="other@example.com")
    r = auth_client(u).get(f"{API}/me/export/")
    assert r.status_code == 200 and "me@example.com" in r.content.decode() and "other@example.com" not in r.content.decode()


def test_invitation_flow(otp_box):
    admin = make_user("admin")
    inv, raw = services.invite_teacher(admin, "new.teacher@example.com", name="New T")
    r = __import__("rest_framework.test", fromlist=["APIClient"]).APIClient().post(
        f"{API}/auth/teacher/accept-invite/", {"token": raw, "name": "New T", "password": PASSWORD}, format="json")
    assert r.status_code == 201
    u = User.objects.get(email="new.teacher@example.com")
    assert u.role == "teacher" and u.email_verified_at and u.teacher_profile.approval_status == "approved"
    # token is single use
    again = __import__("rest_framework.test", fromlist=["APIClient"]).APIClient().post(
        f"{API}/auth/teacher/accept-invite/", {"token": raw, "name": "X", "password": PASSWORD}, format="json")
    assert again.status_code == 400


def test_throttling_on_login(client, settings):
    settings.THROTTLE_ENABLED = True
    from django.core.cache import cache

    cache.clear()
    codes = [client.post(f"{API}/auth/login/", {"identifier": "x@example.com", "password": "Wrong-pass-1!"}, format="json").status_code for _ in range(14)]
    assert 429 in codes
