import threading
from decimal import Decimal

import pytest
from django.db import connection
from django.utils import timezone

from apps.payouts import services
from apps.payouts.models import Payout, TeacherEarning
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/"


def test_visitor_and_role_gates(client, lc_student=None):
    assert client.get(f"{U}teacher/earnings/summary/").status_code == 401
    assert client.get(f"{U}admin/payouts/").status_code == 401
    s = auth_client(make_user("student"))
    assert s.get(f"{U}teacher/earnings/").status_code == 403
    assert s.post(f"{U}teacher/payouts/").status_code == 403
    assert s.get(f"{U}admin/payouts/").status_code == 403
    pending = make_user("teacher")
    pending.teacher_profile.approval_status = "pending"; pending.teacher_profile.save()
    assert auth_client(pending).get(f"{U}teacher/earnings/").status_code == 403
    assert auth_client(make_user("sub_admin")).get(f"{U}admin/payouts/").status_code == 403


def test_release_hold_window(sale, tc):
    e = sale("1000.00", status="pending", available_in_days=3)
    e2 = sale("500.00", status="pending", available_in_days=-1)
    assert services.release_due_earnings() == 1
    e.refresh_from_db(); e2.refresh_from_db()
    assert (e.status, e2.status) == ("pending", "available")
    b = tc.get(f"{U}teacher/earnings/summary/").json()
    assert Decimal(b["pending"]) == Decimal("700.00") and Decimal(b["available"]) == Decimal("350.00")


def test_earning_math_and_listing(sale, tc, course):
    sale("999.00")
    row = tc.get(f"{U}teacher/earnings/").json()["results"][0]
    assert Decimal(row["platform_fee"]) + Decimal(row["teacher_amount"]) == Decimal("999.00")
    assert tc.get(f"{U}teacher/earnings/?status=bogus").status_code == 400
    assert tc.get(f"{U}teacher/earnings/?from=nope").status_code == 400
    assert tc.get(f"{U}teacher/earnings/?status=available&course={course.pk}").json()["count"] == 1
    other = auth_client(make_user("teacher"))
    assert other.get(f"{U}teacher/earnings/").json()["count"] == 0


@pytest.mark.parametrize("fmt", ["csv", "xlsx", "pdf"])
def test_earnings_export(sale, tc, fmt):
    sale("1000.00")
    assert tc.get(f"{U}teacher/earnings/export/?fmt={fmt}").status_code == 200
    assert tc.get(f"{U}teacher/earnings/export/?fmt=exe").status_code == 400


def test_request_payout_happy_path(sale, tc, teacher):
    sale("1000.00"); sale("2000.00")
    sale("5000.00", status="pending", available_in_days=5)           # not yet payable
    r = tc.post(f"{U}teacher/payouts/")
    assert r.status_code == 201, r.content
    p = r.json()
    assert Decimal(p["gross_amount"]) == Decimal("2100.00") and Decimal(p["tds_rate"]) == Decimal("10.00")
    assert Decimal(p["tds_amount"]) == Decimal("210.00") and Decimal(p["net_amount"]) == Decimal("1890.00")
    assert p["statement"]["bank"]["account_number"] == "********9012" and "123456789012" not in str(p)
    assert TeacherEarning.objects.filter(status="locked").count() == 2
    assert tc.post(f"{U}teacher/payouts/").status_code == 409          # one open payout at a time
    assert tc.get(f"{U}teacher/payouts/{p['id']}/").status_code == 200
    assert auth_client(make_user("teacher")).get(f"{U}teacher/payouts/{p['id']}/").status_code == 404
    assert tc.get(f"{U}teacher/payouts/{p['id']}/export/?fmt=csv").status_code == 200


def test_request_validation(sale, tc, teacher):
    assert tc.post(f"{U}teacher/payouts/").json()["error"]["code"] == "below_minimum"
    sale("100.00")                                                    # 70 < 500 minimum
    assert tc.post(f"{U}teacher/payouts/").json()["error"]["code"] == "below_minimum"
    tp = teacher.teacher_profile; tp.bank_account_number = ""; tp.save()
    assert tc.post(f"{U}teacher/payouts/").json()["error"]["code"] == "bank_details_missing"


def test_admin_flow_and_state_machine(sale, tc, admin_c, teacher):
    sale("2000.00")
    pid = tc.post(f"{U}teacher/payouts/").json()["id"]
    assert admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": "UTR1"}, format="json").status_code == 409   # must be approved first
    assert admin_c.get(f"{U}admin/payouts/{pid}/").json()["teacher"]["id"] == teacher.pk
    assert admin_c.post(f"{U}admin/payouts/{pid}/approve/").status_code == 200
    assert admin_c.post(f"{U}admin/payouts/{pid}/approve/").status_code == 409
    assert admin_c.post(f"{U}admin/payouts/{pid}/reject/", {"reason": "x"}, format="json").status_code == 409
    assert admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": ""}, format="json").status_code == 400
    r = admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": "UTR1"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "paid"
    assert admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": "UTR1"}, format="json").status_code == 200      # idempotent retry
    assert admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": "UTR2"}, format="json").status_code == 409
    assert TeacherEarning.objects.filter(status="paid").count() == 1
    assert Decimal(tc.get(f"{U}teacher/earnings/summary/").json()["paid"]) == Decimal("1400.00")
    assert admin_c.get(f"{U}admin/finance/summary/").json()["ledger_issues"] == []


def test_reject_and_failed_return_earnings(sale, tc, admin_c):
    sale("2000.00")
    pid = tc.post(f"{U}teacher/payouts/").json()["id"]
    assert admin_c.post(f"{U}admin/payouts/{pid}/reject/", {"reason": ""}, format="json").status_code == 400
    assert admin_c.post(f"{U}admin/payouts/{pid}/reject/", {"reason": "KYC"}, format="json").status_code == 200
    assert TeacherEarning.objects.get().status == "available"
    pid2 = tc.post(f"{U}teacher/payouts/").json()["id"]
    admin_c.post(f"{U}admin/payouts/{pid2}/approve/")
    assert admin_c.post(f"{U}admin/payouts/{pid2}/failed/", {"reason": "bank down"}, format="json").status_code == 200
    assert TeacherEarning.objects.get().status == "available" and tc.post(f"{U}teacher/payouts/").status_code == 201


def test_duplicate_reference_across_payouts(sale, tc, admin_c, teacher):
    sale("2000.00")
    a = tc.post(f"{U}teacher/payouts/").json()["id"]
    admin_c.post(f"{U}admin/payouts/{a}/approve/")
    admin_c.post(f"{U}admin/payouts/{a}/paid/", {"reference": "U9"}, format="json")
    sale("2000.00")
    b = tc.post(f"{U}teacher/payouts/").json()["id"]
    admin_c.post(f"{U}admin/payouts/{b}/approve/")
    assert admin_c.post(f"{U}admin/payouts/{b}/paid/", {"reference": "U9"}, format="json").json()["error"]["code"] == "duplicate_reference"


def test_refund_clawback_netted_against_next_payout(sale, tc, admin_c, teacher):
    first = sale("2000.00")                                         # teacher share 1400
    pid = tc.post(f"{U}teacher/payouts/").json()["id"]
    admin_c.post(f"{U}admin/payouts/{pid}/approve/")
    admin_c.post(f"{U}admin/payouts/{pid}/paid/", {"reference": "U1"}, format="json")
    first.refresh_from_db()
    first.reversed_amount = Decimal("700.00"); first.save()          # half refunded after payment
    assert Decimal(tc.get(f"{U}teacher/earnings/summary/").json()["clawback_pending"]) == Decimal("700.00")
    sale("2000.00")                                                  # +1400 available
    p = tc.post(f"{U}teacher/payouts/").json()
    assert Decimal(p["gross_amount"]) == Decimal("700.00")
    assert services.clawback_debt(teacher) == 0
    assert tc.get(f"{U}teacher/earnings/summary/").json()["clawback_pending"] == "0.00"
    admin_c.post(f"{U}admin/payouts/{p['id']}/reject/", {"reason": "recheck"}, format="json")
    assert services.clawback_debt(teacher) == Decimal("700.00")      # restored on rejection
    assert services.ledger_check() == []


def test_debt_larger_than_balance_blocks_payout(sale, tc, teacher):
    first = sale("2000.00", status="paid")
    first.reversed_amount = Decimal("1400.00"); first.save()
    sale("1000.00")                                                  # 700 available, debt 1400
    assert tc.post(f"{U}teacher/payouts/").json()["error"]["code"] == "below_minimum"
    assert Decimal(tc.get(f"{U}teacher/earnings/summary/").json()["available"]) == 0


def test_fully_reversed_earning_excluded(sale, tc, teacher):
    e = sale("2000.00"); e.reversed_amount = e.teacher_amount; e.status = "reversed"; e.save()
    sale("500.00")
    assert tc.post(f"{U}teacher/payouts/").json()["error"]["code"] == "below_minimum"


def test_admin_list_filters_and_finance_perm(sale, tc, admin_c):
    sale("2000.00")
    tc.post(f"{U}teacher/payouts/")
    assert admin_c.get(f"{U}admin/payouts/?status=requested").json()["count"] == 1
    assert admin_c.get(f"{U}admin/payouts/?status=paid").json()["count"] == 0
    assert admin_c.get(f"{U}admin/finance/summary/").json()["payouts"]["requested"]["count"] == 1
    assert admin_c.get(f"{U}admin/payouts/999/").status_code == 404
    assert auth_client(make_user("support")).get(f"{U}admin/finance/summary/").status_code == 403


@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_create_one_payout(sale, teacher):
    sale("2000.00"); sale("3000.00")
    out = []

    def go():
        try:
            out.append(services.request_payout(teacher).pk)
        except Exception as e:                                       # noqa: BLE001
            out.append(type(e).__name__)
        finally:
            connection.close()

    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert Payout.objects.count() == 1 and sum(isinstance(x, int) for x in out) == 1
    assert Payout.objects.get().gross_amount == Decimal("3500.00")


@pytest.mark.django_db(transaction=True)
def test_concurrent_mark_paid_once(sale, teacher):
    sale("2000.00")
    p = services.request_payout(teacher)
    admin = make_user("admin")
    services.approve(admin, p.pk)
    out = []

    def go(ref):
        try:
            out.append(services.mark_paid(admin, p.pk, ref).status)
        except Exception as e:                                       # noqa: BLE001
            out.append(type(e).__name__)
        finally:
            connection.close()

    ts = [threading.Thread(target=go, args=(f"R{i}",)) for i in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert out.count("paid") == 1 and Payout.objects.get().status == "paid"
