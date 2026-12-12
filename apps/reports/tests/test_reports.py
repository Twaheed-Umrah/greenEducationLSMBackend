from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.utils import timezone

from apps.commerce.models import Order, OrderItem
from apps.enrollments import services as enr
from apps.payouts.models import TeacherEarning
from apps.reports import registry, services
from apps.reports.models import ScheduledReport
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/"


@pytest.fixture
def world(teacher, make_course):
    c1 = make_course(teacher, title="Mine", lessons=2)
    other_t = make_user("teacher")
    c2 = make_course(other_t, title="Theirs", lessons=1)
    s1, s2 = make_user("student"), make_user("student")
    for s, c in ((s1, c1), (s2, c1), (s1, c2)):
        enr.enroll(s, c, "free")
    for c, amt in ((c1, "1000.00"), (c2, "400.00")):
        o = Order.objects.create(user=s1, number=f"O-{c.pk}", status="paid", subtotal=amt, total=amt, paid_at=timezone.now())
        it = OrderItem.objects.create(order=o, course=c, title=c.title, teacher=c.teacher, list_price=amt, unit_price=amt, total=amt)
        TeacherEarning.objects.create(teacher=c.teacher, order_item=it, course=c, sale_amount=amt, platform_percent=30, platform_fee=Decimal(amt) * Decimal("0.3"),
                                      teacher_amount=Decimal(amt) * Decimal("0.7"), available_at=timezone.now())
    return {"c1": c1, "c2": c2, "other_t": other_t}


@pytest.fixture
def adm():
    return auth_client(make_user("admin"))


# ------------------------------------------------------------------ access
def test_gates(client, world, teacher, adm):
    assert client.get(f"{U}admin/dashboard/").status_code == 401
    assert client.get(f"{U}teacher/dashboard/").status_code == 401
    s = auth_client(make_user("student"))
    assert s.get(f"{U}admin/dashboard/").status_code == 403 and s.get(f"{U}teacher/reports/").status_code == 403
    t = auth_client(teacher)
    assert t.get(f"{U}admin/reports/").status_code == 403 and t.get(f"{U}admin/dashboard/").status_code == 403
    assert auth_client(make_user("support")).get(f"{U}admin/dashboard/").status_code == 200
    assert adm.get(f"{U}teacher/dashboard/").status_code == 403


def test_finance_gate_for_sub_admin(world, adm):
    sub = auth_client(make_user("sub_admin"))
    keys = [r["key"] for r in sub.get(f"{U}admin/reports/").json()]
    assert "enrollments" in keys and "revenue" not in keys and "transactions" not in keys
    assert sub.get(f"{U}admin/reports/revenue/").status_code == 403
    assert sub.post(f"{U}admin/reports/revenue/export/", {"fmt": "csv"}, format="json").status_code == 403
    assert "revenue" not in sub.get(f"{U}admin/dashboard/").json()
    assert "revenue" in adm.get(f"{U}admin/dashboard/").json()


# ------------------------------------------------------------------ every report runs
@pytest.mark.parametrize("key", list(registry.REPORTS))
def test_every_report_runs_for_admin(key, world, adm):
    q = f"?course={world['c1'].pk}" if key == "dropoff" else ""
    r = adm.get(f"{U}admin/reports/{key}/{q}")
    assert r.status_code == 200, r.content
    d = r.json()
    assert d["columns"] and all(len(row) == len(d["columns"]) for row in d["rows"])


@pytest.mark.parametrize("key", [k for k, r in registry.REPORTS.items() if r.teacher])
def test_every_teacher_report_runs(key, world, teacher):
    q = f"?course={world['c1'].pk}" if key == "dropoff" else ""
    assert auth_client(teacher).get(f"{U}teacher/reports/{key}/{q}").status_code == 200


def test_teacher_scope_isolated(world, teacher):
    t = auth_client(teacher)
    rows = t.get(f"{U}teacher/reports/enrollments/").json()["rows"]
    assert [r[1] for r in rows] == ["Mine"]
    rev = t.get(f"{U}teacher/reports/revenue/").json()["rows"]
    assert rev and Decimal(rev[0][4]) == Decimal("700.00")
    assert t.get(f"{U}teacher/reports/dropoff/?course={world['c2'].pk}").status_code == 404
    assert t.get(f"{U}teacher/reports/enrollments/?course={world['c2'].pk}").status_code == 404
    assert t.get(f"{U}teacher/reports/registrations/").status_code == 404        # admin-only report
    assert t.get(f"{U}teacher/reports/teacher_revenue/").status_code == 404


def test_admin_numbers_match_data(world, adm):
    rows = adm.get(f"{U}admin/reports/enrollments/").json()["rows"]
    assert {r[1]: r[2] for r in rows} == {"Mine": 2, "Theirs": 1}
    rev = adm.get(f"{U}admin/reports/revenue/").json()["rows"]
    assert Decimal(rev[0][2]) == Decimal("1400.00") and rev[0][1] == 2
    d = adm.get(f"{U}admin/dashboard/").json()
    assert d["users"]["students"] == 2 and d["courses"]["published"] == 2 and d["enrollments"]["total"] == 3
    assert d["revenue"]["total"] == "1400.00" and len(d["trends"]["signups"]) == 30
    assert d["top_courses"][0]["title"] == "Mine"
    cr = adm.get(f"{U}admin/reports/course_revenue/").json()["rows"]
    assert Decimal(cr[0][5]) == Decimal("700.00")


def test_teacher_dashboard(world, teacher):
    d = auth_client(teacher).get(f"{U}teacher/dashboard/").json()
    assert d["courses"]["published"] == 1 and d["students"]["students"] == 2
    assert d["earnings"]["available"] == "700.00" or d["earnings"]["pending"] == "700.00"
    assert len(d["enrollment_trend"]) == 30 and sum(x["count"] for x in d["enrollment_trend"]) == 2


# ------------------------------------------------------------------ params
@pytest.mark.parametrize("q", ["from=bad", "to=2026-13-01", "from=2026-05-02&to=2026-05-01", "from=2020-01-01&to=2026-01-01", "course=abc", "limit=x", "days=0", "days=9999"])
def test_bad_params_400(q, world, adm):
    assert adm.get(f"{U}admin/reports/enrollments/?{q}").status_code == 400


def test_date_window_filters(world, adm):
    old = (timezone.localdate() - timedelta(days=200)).isoformat()
    assert adm.get(f"{U}admin/reports/enrollments/?from={old}&to={old}").json()["rows"] == []
    assert adm.get(f"{U}admin/reports/dropoff/").status_code == 400
    assert adm.get(f"{U}admin/reports/nope/").status_code == 404


# ------------------------------------------------------------------ exports
@pytest.mark.parametrize("fmt", ["csv", "xlsx", "pdf"])
def test_export_roundtrip(fmt, world, adm):
    r = adm.post(f"{U}admin/reports/enrollments/export/", {"fmt": fmt}, format="json")
    assert r.status_code == 202, r.content
    j = r.json()
    assert j["status"] == "ready" and j["row_count"] == 2 and j["download_url"]
    url = j["download_url"].split("testserver")[-1]
    assert adm.get(url).status_code == 200
    other = auth_client(make_user("admin"))
    assert other.get(url).status_code in (403, 404)
    assert other.get(f"{U}admin/reports/exports/{j['id']}/").status_code == 404
    assert adm.get(f"{U}admin/reports/exports/").json()["count"] == 1


def test_export_validation_and_teacher_scope(world, adm, teacher):
    assert adm.post(f"{U}admin/reports/enrollments/export/", {"fmt": "exe"}, format="json").status_code == 400
    assert adm.post(f"{U}admin/reports/enrollments/export/", {"params": {"from": "x"}}, format="json").status_code == 400
    assert adm.post(f"{U}admin/reports/nope/export/", {}, format="json").status_code == 404
    t = auth_client(teacher)
    j = t.post(f"{U}teacher/reports/enrollments/export/", {"fmt": "csv"}, format="json").json()
    from apps.common.models import ExportJob
    assert ExportJob.objects.get(pk=j["id"]).row_count == 1
    assert t.post(f"{U}teacher/reports/registrations/export/", {}, format="json").status_code == 404
    assert t.post(f"{U}teacher/reports/enrollments/export/", {"params": {"course": str(world["c2"].pk)}}, format="json").status_code == 404


def test_export_csv_injection_safe(world, adm, teacher):
    world["c1"].title = "=HYPERLINK(\"http://x\")"
    world["c1"].save()
    j = adm.post(f"{U}admin/reports/enrollments/export/", {"fmt": "csv"}, format="json").json()
    body = adm.get(j["download_url"].split("testserver")[-1]).getvalue().decode() if hasattr(adm.get(j["download_url"].split("testserver")[-1]), "getvalue") else b"".join(adm.get(j["download_url"].split("testserver")[-1]).streaming_content).decode()
    assert "'=HYPERLINK" in body


# ------------------------------------------------------------------ scheduled
def sched(adm, **kw):
    staff = make_user("admin")
    b = {"name": "Weekly", "report": "enrollments", "recipients": [staff.email], "frequency": "weekly", "fmt": "csv", "params": {"days": 7},
         "next_run_at": (timezone.now() + timedelta(days=1)).isoformat(), **kw}
    return adm.post(f"{U}admin/reports/scheduled/", b, format="json"), staff


def test_scheduled_crud_and_validation(world, adm):
    r, staff = sched(adm)
    assert r.status_code == 201, r.content
    assert sched(adm, report="nope")[0].status_code == 400
    assert sched(adm, recipients=["student@example.com"])[0].status_code == 400
    assert sched(adm, recipients=[])[0].status_code == 400
    assert sched(adm, next_run_at=(timezone.now() - timedelta(hours=1)).isoformat())[0].status_code == 400
    assert sched(adm, params={"days": 9999})[0].status_code == 400
    sub = auth_client(make_user("sub_admin"))
    assert sub.get(f"{U}admin/reports/scheduled/").status_code == 200
    assert sub.post(f"{U}admin/reports/scheduled/", {}, format="json").status_code == 403
    assert sched(sub, report="revenue")[0].status_code == 403
    sid = r.json()["id"]
    assert adm.patch(f"{U}admin/reports/scheduled/{sid}/", {"is_active": False}, format="json").status_code == 200
    assert adm.delete(f"{U}admin/reports/scheduled/{sid}/").status_code == 204


def test_scheduled_send_once_and_advances(world, adm):
    r, staff = sched(adm)
    sr = ScheduledReport.objects.get()
    sr.next_run_at = timezone.now() - timedelta(minutes=1); sr.save()
    assert services.send_scheduled() == 1
    assert len(mail.outbox) == 1 and mail.outbox[0].attachments and mail.outbox[0].to == [staff.email]
    sr.refresh_from_db()
    assert sr.next_run_at > timezone.now() and "sent" in sr.last_status
    assert services.send_scheduled() == 0 and len(mail.outbox) == 1


def test_scheduled_deactivated_recipient_not_mailed(world, adm):
    r, staff = sched(adm)
    ScheduledReport.objects.update(next_run_at=timezone.now() - timedelta(minutes=1))
    staff.status = "suspended"; staff.save()
    services.send_scheduled()
    assert mail.outbox == [] and "failed" in ScheduledReport.objects.get().last_status


def test_dashboard_query_budget(world, adm, django_assert_max_num_queries):
    from django.core.cache import cache
    cache.clear()
    with django_assert_max_num_queries(40):
        assert adm.get(f"{U}admin/dashboard/").status_code == 200
