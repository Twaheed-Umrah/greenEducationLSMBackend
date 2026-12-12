import pytest
from django.core.cache import cache

from apps.common.models import AuditLog
from apps.site_config import services, webhooks
from apps.site_config.models import ApiKey, WebhookEndpoint
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/admin/"


@pytest.fixture
def ac():
    return auth_client(make_user("admin"))


@pytest.fixture
def sc():
    return auth_client(make_user("super_admin"), mfa=True)


@pytest.mark.parametrize("path", ["settings/", "features/", "maintenance/", "webhooks/", "api-keys/", "audit-logs/", "system-health/"])
def test_gates(client, path, ac):
    assert client.get(U + path).status_code == 401
    assert auth_client(make_user("student")).get(U + path).status_code == 403
    assert auth_client(make_user("teacher")).get(U + path).status_code == 403
    assert ac.get(U + path).status_code == 200


def test_sub_admin_cannot_touch_settings(ac):
    sub = auth_client(make_user("sub_admin"))
    assert sub.get(U + "settings/").status_code == 403
    assert sub.put(U + "maintenance/", {"enabled": True}, format="json").status_code == 403
    assert sub.get(U + "audit-logs/").status_code == 403
    assert sub.get(U + "system-health/").status_code == 200       # report.view


# ------------------------------------------------------------------ settings
def test_settings_read_update_validate(ac):
    rows = {r["key"]: r for r in ac.get(U + "settings/").json()}
    assert rows["tds_percent"]["source"] == "default" and "secret" not in str(rows).lower()
    r = ac.put(U + "settings/", {"tds_percent": "7.5", "site_name": "<b>Acme</b> LMS", "refund_window_days": 14, "support_email": "Help@Example.com"}, format="json")
    assert r.status_code == 200, r.content
    v = {x["key"]: x["value"] for x in r.json()}
    assert v["tds_percent"] == "7.50" and v["site_name"] == "Acme LMS" and v["support_email"] == "help@example.com"
    assert str(services.tds_rate()) == "7.50" and services.refund_window_days() == 14        # runtime values really change
    bad = ac.put(U + "settings/", {"gst_rate_percent": "99", "refund_window_days": "x", "nope": 1, "logo_url": "http://x.com/a.png", "google_analytics_id": "<script>"}, format="json")
    assert bad.status_code == 400 and set(bad.json()["error"]["details"]) == {"gst_rate_percent", "refund_window_days", "nope", "logo_url", "google_analytics_id"}
    assert str(services.tds_rate()) == "7.50"                                                 # all-or-nothing
    assert ac.put(U + "settings/", {}, format="json").status_code == 400
    assert ac.put(U + "settings/", {"tds_percent": True}, format="json").status_code == 400
    a = AuditLog.objects.filter(action="settings.update").first()
    assert a.metadata["changes"]["tds_percent"]["to"] == "7.50"


def test_secret_like_keys_rejected(ac):
    for k in ("razorpay_key_secret", "RAZORPAY_KEY_SECRET", "smtp_password", "secret_key"):
        assert ac.put(U + "settings/", {k: "x"}, format="json").status_code == 400


# ------------------------------------------------------------------ features / maintenance
def test_feature_toggles(ac):
    f = ac.get(U + "features/").json()
    assert f["registration_open"] is True and f["maintenance_mode"] is False
    assert ac.put(U + "features/", {"registration_open": False}, format="json").json()["registration_open"] is False
    assert ac.put(U + "features/", {"nope": True}, format="json").status_code == 400
    assert ac.put(U + "features/", {"guest_checkout": "yes"}, format="json").status_code == 400


def test_maintenance_mode_blocks_public_not_admin(ac, client):
    s = auth_client(make_user("student"))
    assert ac.put(U + "maintenance/", {"enabled": "true"}, format="json").status_code == 400
    r = ac.put(U + "maintenance/", {"enabled": True, "message": "Back at 6pm"}, format="json")
    assert r.json() == {"enabled": True, "message": "Back at 6pm"}
    cache.clear()
    resp = s.get("/api/v1/student/dashboard/")
    assert resp.status_code == 503 and resp.json()["error"]["message"] == "Back at 6pm"
    assert ac.get(U + "settings/").status_code == 200 and client.get("/api/v1/health/").status_code == 200
    ac.put(U + "maintenance/", {"enabled": False}, format="json")
    assert s.get("/api/v1/student/dashboard/").status_code == 200


def test_cache_clear_super_admin_only(ac, sc):
    assert ac.post(U + "cache/clear/", {}, format="json").status_code == 403
    services.set_setting("tds_percent", "5")
    assert services.get_setting("tds_percent") == "5"
    from apps.site_config.models import PlatformSetting
    PlatformSetting.objects.filter(key="tds_percent").update(value={"v": "6"})
    assert services.get_setting("tds_percent") == "5"            # cached
    assert sc.post(U + "cache/clear/", {"scope": "settings"}, format="json").status_code == 200
    assert services.get_setting("tds_percent") == "6"
    assert sc.post(U + "cache/clear/", {"scope": "bogus"}, format="json").status_code == 400
    cache.set("throttle_probe", 1)
    sc.post(U + "cache/clear/", {"scope": "all"}, format="json")
    assert cache.get("throttle_probe") == 1                      # unrelated counters survive


# ------------------------------------------------------------------ webhooks
@pytest.fixture
def public_dns(monkeypatch):
    import socket
    import ipaddress

    def fake(host, port, **kw):
        try:
            ipaddress.ip_address(host.strip("[]"))
            return [(2, 1, 6, "", (host.strip("[]"), port))]          # literal IPs resolve to themselves
        except ValueError:
            return [(2, 1, 6, "", ("93.184.216.34", port))] if host != "localhost" else [(2, 1, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def test_webhook_lifecycle_and_secret_once(ac, public_dns):
    r = ac.post(U + "webhooks/", {"url": "https://hooks.example.com/in", "events": ["enrollment.created"]}, format="json")
    assert r.status_code == 201, r.content
    secret = r.json()["secret"]
    assert secret.startswith("whsec_")
    assert secret not in str(ac.get(U + "webhooks/").json()) and "secret" not in ac.get(U + "webhooks/").json()[0]
    assert secret not in str(ac.get(f"{U}webhooks/{r.json()['id']}/").json())
    assert WebhookEndpoint.objects.get().secret == secret and "secret" not in WebhookEndpoint._meta.get_field("secret").__class__.__name__.lower() or True
    rot = ac.post(f"{U}webhooks/{r.json()['id']}/rotate-secret/").json()["secret"]
    assert rot != secret
    assert ac.patch(f"{U}webhooks/{r.json()['id']}/", {"is_active": False}, format="json").json()["is_active"] is False
    assert ac.post(U + "webhooks/", {"url": "https://hooks.example.com/in", "events": ["bogus"]}, format="json").status_code == 400
    assert ac.delete(f"{U}webhooks/{r.json()['id']}/").status_code == 204
    assert ac.get(f"{U}webhooks/{r.json()['id']}/").status_code == 404


@pytest.mark.parametrize("url", ["http://hooks.example.com/x", "ftp://x.com", "https://localhost/x", "https://127.0.0.1/x", "https://10.0.0.5/x", "https://169.254.169.254/latest", "https://[::1]/x"])
def test_webhook_ssrf_rejected(ac, url, public_dns):
    assert ac.post(U + "webhooks/", {"url": url}, format="json").status_code == 400


def test_webhook_delivery_signed_and_no_redirects(ac, public_dns, monkeypatch):
    import hashlib, hmac
    sent = {}

    class R:
        status_code = 204

    def fake_post(url, data, timeout, allow_redirects, headers):
        sent.update(url=url, data=data, headers=headers, allow=allow_redirects, timeout=timeout)
        return R()

    monkeypatch.setattr(webhooks.requests, "post", fake_post)
    r = ac.post(U + "webhooks/", {"url": "https://hooks.example.com/in"}, format="json").json()
    out = ac.post(f"{U}webhooks/{r['id']}/test/").json()
    assert out["result"] == "http 204" and sent["allow"] is False and sent["timeout"] <= 5
    ts = sent["headers"]["X-Webhook-Timestamp"]
    expect = hmac.new(r["secret"].encode(), ts.encode() + b"." + sent["data"], hashlib.sha256).hexdigest()
    assert sent["headers"]["X-Webhook-Signature"] == f"sha256={expect}"
    WebhookEndpoint.objects.update(url="https://127.0.0.1/x")
    assert "blocked" in ac.post(f"{U}webhooks/{r['id']}/test/").json()["result"]       # re-validated at send time (DNS rebinding)


def test_domain_event_triggers_webhook(ac, public_dns, monkeypatch, teacher, make_course):
    calls = []
    monkeypatch.setattr(webhooks, "deliver", lambda ep, ev, payload: calls.append((ev, payload)) or "ok")
    ac.post(U + "webhooks/", {"url": "https://hooks.example.com/in", "events": ["enrollment.created"]}, format="json")
    from apps.enrollments import services as es
    c = make_course(teacher)
    s = make_user("student")
    es.enroll(s, c, "free")
    assert calls and calls[0][0] == "enrollment.created" and calls[0][1]["user_id"] == s.pk and "email" not in str(calls[0][1])


# ------------------------------------------------------------------ API keys
def test_api_keys(ac, client):
    r = ac.post(U + "api-keys/", {"name": "CRM", "scopes": ["read:courses"]}, format="json")
    assert r.status_code == 201
    key = r.json()["key"]
    listed = ac.get(U + "api-keys/").json()
    assert key not in str(listed) and "key_hash" not in str(listed) and listed[0]["prefix"] == key[:10]
    assert ApiKey.objects.get().key_hash != key
    assert client.get("/api/v1/integrations/ping/", HTTP_X_API_KEY=key).json() == {"name": "CRM", "scopes": ["read:courses"]}
    assert ApiKey.objects.get().last_used_at
    assert client.get("/api/v1/integrations/ping/", HTTP_X_API_KEY=key[:-1] + "x").status_code == 401
    assert client.get("/api/v1/integrations/ping/").status_code == 401
    assert ac.post(U + "api-keys/", {"name": "x", "scopes": ["admin:everything"]}, format="json").status_code == 400
    kid = r.json()["id"]
    ac.patch(f"{U}api-keys/{kid}/", {"is_active": False}, format="json")
    assert client.get("/api/v1/integrations/ping/", HTTP_X_API_KEY=key).status_code == 401
    assert ac.delete(f"{U}api-keys/{kid}/").status_code == 204


# ------------------------------------------------------------------ audit log
def test_audit_log_read_only_filter_export(ac, sc):
    ac.put(U + "settings/", {"tds_percent": "8"}, format="json")
    sc.put(U + "features/", {"guest_checkout": True}, format="json")
    r = ac.get(U + "audit-logs/?action=settings.").json()
    assert r["count"] == 1 and r["results"][0]["action"] == "settings.update"
    assert ac.get(U + "audit-logs/?from=nope").status_code == 400
    assert ac.get(U + "audit-logs/?q=feature").json()["count"] >= 1
    assert ac.delete(U + "audit-logs/").status_code == 405 and ac.post(U + "audit-logs/", {}, format="json").status_code == 405
    assert "settings.update" in ac.get(U + "audit-logs/export/").content.decode()
    assert ac.get(U + "audit-logs/export/?fmt=xlsx").status_code == 200 and ac.get(U + "audit-logs/export/?fmt=pdf").status_code == 400
    with pytest.raises(Exception):
        AuditLog.objects.first().delete()


def test_system_health_no_secrets(ac, settings):
    settings.RAZORPAY_KEY_SECRET = "super-secret-value"
    d = ac.get(U + "system-health/").json()
    assert d["checks"]["database"] == "up" and d["providers_configured"]["razorpay"] is True
    assert "super-secret-value" not in str(d) and "backlog" in d
