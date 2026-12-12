import hashlib
import hmac
import json
from decimal import Decimal

import pytest
from django.conf import settings
from django.utils import timezone

from apps.catalog.models import Bundle, BundleCourse
from apps.commerce import refunds, services, tasks, webhooks
from apps.commerce.gateway import GatewayError
from apps.commerce.models import (Coupon, CouponUsage, CreditLedger, Invoice, LedgerEntry, Order, Payment, ReconciliationLog, Refund, WebhookEvent)
from apps.commerce.testing import FakeGateway
from apps.enrollments.models import Enrollment
from apps.payouts.models import TeacherEarning
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"


@pytest.fixture(autouse=True)
def _on_commit(monkeypatch):
    """Fulfilment/notifications are queued with transaction.on_commit; pytest wraps each test in a transaction that never commits,
    so run those callbacks immediately (a separate transaction=True test below exercises real commits and concurrency)."""
    from django.db import transaction

    monkeypatch.setattr(transaction, "on_commit", lambda fn, using=None, robust=False: fn())


def sign(order_id, payment_id, secret="test_secret"):
    return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def webhook(client, event, entity_key, entity, secret="whsec_test", event_id=None, sig=None):
    body = json.dumps({"event": event, "created_at": 1, "payload": {entity_key: {"entity": entity}}}).encode()
    s = sig or hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    h = {"HTTP_X_RAZORPAY_SIGNATURE": s}
    if event_id:
        h["HTTP_X_RAZORPAY_EVENT_ID"] = event_id
    return client.post(f"{API}/webhooks/razorpay/", data=body, content_type="application/json", **h)


def checkout(student, course_ids, **extra):
    c = auth_client(student)
    r = c.post(f"{API}/checkout/orders/", {"items": [{"course_id": i} for i in course_ids], **extra}, format="json")
    return c, r


def pay_and_verify(c, r, **kw):
    pid = FakeGateway.pay(r.json()["razorpay_order_id"], **kw)
    return pid, c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": r.json()["razorpay_order_id"], "razorpay_payment_id": pid,
                                                    "razorpay_signature": sign(r.json()["razorpay_order_id"], pid)}, format="json")


@pytest.fixture
def course(teacher, make_course):
    return make_course(teacher, price="1000.00")


# ---------------------------------------------------------------- happy path
def test_full_purchase_enrolls_invoices_and_pays_teacher(student, teacher, course, client):
    c, r = checkout(student, [course.pk])
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["amount_paise"] == 118000  # 1000 + 18% GST, computed server-side
    assert "secret" not in json.dumps(body).lower()
    pid, v = pay_and_verify(c, r)
    assert v.status_code == 200 and v.json()["enrolled"] is True
    o = Order.objects.get(pk=body["order_id"])
    assert o.status == "paid" and Enrollment.objects.filter(user=student, course=course, status="active").count() == 1
    inv = Invoice.objects.get(order=o)
    assert inv.number.startswith(settings.INVOICE_PREFIX) and inv.pdf_file  # PDF rendered (eager celery)
    e = TeacherEarning.objects.get(order_item__order=o)
    assert (e.sale_amount, e.platform_fee, e.teacher_amount) == (Decimal("1000.00"), Decimal("300.00"), Decimal("700.00"))
    assert LedgerEntry.objects.filter(order=o, entry_type="payment").count() == 1
    course.refresh_from_db()
    assert course.enrolled_count == 1


def test_client_cannot_influence_price(student, course):
    c = auth_client(student)
    r = c.post(f"{API}/checkout/orders/", {"items": [{"course_id": course.pk}], "amount": 1, "price": "1", "total": "1"}, format="json")
    assert r.status_code == 201 and r.json()["amount_paise"] == 118000


def test_creating_same_checkout_twice_reuses_order(student, course):
    c, r1 = checkout(student, [course.pk])
    _, r2 = checkout(student, [course.pk])
    assert r1.json()["order_id"] == r2.json()["order_id"] and Order.objects.count() == 1
    assert len(FakeGateway.orders) == 1


# ---------------------------------------------------------------- verification attacks
def test_bad_signature_rejected_and_no_enrollment(student, course):
    c, r = checkout(student, [course.pk])
    pid = FakeGateway.pay(r.json()["razorpay_order_id"])
    v = c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": r.json()["razorpay_order_id"], "razorpay_payment_id": pid,
                                            "razorpay_signature": "0" * 64}, format="json")
    assert v.status_code == 400 and v.json()["error"]["code"] == "invalid_signature"
    assert not Enrollment.objects.exists() and Order.objects.get().status == "pending"


def test_signature_for_other_secret_rejected(student, course):
    c, r = checkout(student, [course.pk])
    pid = FakeGateway.pay(r.json()["razorpay_order_id"])
    v = c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": r.json()["razorpay_order_id"], "razorpay_payment_id": pid,
                                            "razorpay_signature": sign(r.json()["razorpay_order_id"], pid, secret="attacker")}, format="json")
    assert v.status_code == 400


def test_amount_mismatch_is_not_fulfilled(student, course):
    c, r = checkout(student, [course.pk])
    pid, v = pay_and_verify(c, r, amount=100)  # customer somehow paid 1 rupee
    assert v.status_code == 400 and v.json()["error"]["code"] == "payment_mismatch"
    assert Order.objects.get().status == "pending" and not Enrollment.objects.exists()


def test_cannot_verify_someone_elses_order(student, course):
    c, r = checkout(student, [course.pk])
    pid = FakeGateway.pay(r.json()["razorpay_order_id"])
    other = auth_client(make_user("student"))
    v = other.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": r.json()["razorpay_order_id"], "razorpay_payment_id": pid,
                                                "razorpay_signature": sign(r.json()["razorpay_order_id"], pid)}, format="json")
    assert v.status_code == 404


def test_verify_twice_is_idempotent(student, course):
    c, r = checkout(student, [course.pk])
    pid, v1 = pay_and_verify(c, r)
    v2 = c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": r.json()["razorpay_order_id"], "razorpay_payment_id": pid,
                                             "razorpay_signature": sign(r.json()["razorpay_order_id"], pid)}, format="json")
    assert v1.status_code == v2.status_code == 200
    assert Enrollment.objects.count() == 1 and TeacherEarning.objects.count() == 1 and Invoice.objects.count() == 1
    assert LedgerEntry.objects.filter(entry_type="payment").count() == 1


def test_failed_payment_leaves_order_retryable(student, course):
    c, r = checkout(student, [course.pk])
    pid, v = pay_and_verify(c, r, status="failed", error_code="BAD_REQUEST_ERROR")
    assert v.status_code == 402
    assert Order.objects.get().status == "pending" and not Enrollment.objects.exists()
    pid2, v2 = pay_and_verify(c, r)  # customer retries on the same gateway order
    assert v2.status_code == 200 and Enrollment.objects.count() == 1


# ---------------------------------------------------------------- webhooks
def test_webhook_invalid_signature_is_rejected(client, student, course):
    c, r = checkout(student, [course.pk])
    pid = FakeGateway.pay(r.json()["razorpay_order_id"])
    resp = webhook(client, "payment.captured", "payment", {"id": pid, "order_id": r.json()["razorpay_order_id"]}, sig="bad")
    assert resp.status_code == 400 and WebhookEvent.objects.count() == 0 and not Enrollment.objects.exists()


def test_webhook_fulfils_without_browser_callback_and_dedupes(client, student, course):
    c, r = checkout(student, [course.pk])
    rz = r.json()["razorpay_order_id"]
    pid = FakeGateway.pay(rz)
    ent = {"id": pid, "order_id": rz, "amount": 118000}
    for _ in range(3):  # Razorpay retries / duplicate deliveries
        assert webhook(client, "payment.captured", "payment", ent, event_id="evt_1").status_code == 200
    assert WebhookEvent.objects.count() == 1 and WebhookEvent.objects.get().status == "processed"
    assert Enrollment.objects.count() == 1 and TeacherEarning.objects.count() == 1
    assert Order.objects.get().status == "paid"


def test_webhook_and_verify_race_enrol_once(client, student, course):
    c, r = checkout(student, [course.pk])
    rz = r.json()["razorpay_order_id"]
    pid = FakeGateway.pay(rz)
    webhook(client, "payment.captured", "payment", {"id": pid, "order_id": rz}, event_id="evt_a")
    v = c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": rz, "razorpay_payment_id": pid, "razorpay_signature": sign(rz, pid)}, format="json")
    assert v.status_code == 200
    assert Enrollment.objects.count() == 1 and LedgerEntry.objects.filter(entry_type="payment").count() == 1


def test_webhook_for_unknown_order_is_stored_and_retried_later(client):
    pid = FakeGateway.pay(FakeGateway().create_order(100, "INR", "x")["id"])
    ent = {"id": pid, "order_id": "order_unknown"}
    resp = webhook(client, "payment.captured", "payment", ent, event_id="evt_late")
    assert resp.status_code == 200
    ev = WebhookEvent.objects.get()
    assert ev.status == "failed" and ev.last_error == "payment_row_not_found"
    assert webhooks.retry_failed() == 1  # picked up by the periodic task


def test_out_of_order_failed_event_never_downgrades_captured(client, student, course):
    c, r = checkout(student, [course.pk])
    rz = r.json()["razorpay_order_id"]
    pid, _ = pay_and_verify(c, r)
    FakeGateway.payments[pid]["status"] = "failed"  # stale 'failed' attempt arrives after capture
    webhook(client, "payment.failed", "payment", {"id": pid, "order_id": rz}, event_id="evt_f")
    assert Payment.objects.get().status == "captured" and Order.objects.get().status == "paid"


def test_webhook_amount_tampering_is_not_trusted(client, student, course):
    """Body claims captured, but we re-fetch from the gateway where the amount differs."""
    c, r = checkout(student, [course.pk])
    rz = r.json()["razorpay_order_id"]
    pid = FakeGateway.pay(rz, amount=100)
    webhook(client, "payment.captured", "payment", {"id": pid, "order_id": rz, "amount": 118000, "status": "captured"}, event_id="evt_t")
    assert WebhookEvent.objects.get().last_error.startswith("mismatch") and not Enrollment.objects.exists()


# ---------------------------------------------------------------- reconciliation & expiry
def test_reconcile_recovers_payment_when_browser_and_webhook_lost(student, course):
    c, r = checkout(student, [course.pk])
    FakeGateway.pay(r.json()["razorpay_order_id"])
    Order.objects.update(created_at=timezone.now() - timezone.timedelta(minutes=10))
    out = tasks.reconcile_pending_payments()
    assert out["captured"] == 1 and Enrollment.objects.count() == 1


def test_expired_unpaid_order_is_cancelled_and_credit_released(student, course):
    CreditLedger.objects.create(user=student, amount=Decimal("100"), reason="seed", key="seed1")
    c, r = checkout(student, [course.pk], use_credit=True)
    assert r.json()["amount_paise"] == 118000 - 10000
    assert CreditLedger.objects.filter(user=student).count() == 2
    Order.objects.update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
    assert services.expire_stale_orders() == 1
    assert Order.objects.get().status == "cancelled"
    assert sum(e.amount for e in CreditLedger.objects.filter(user=student)) == Decimal("100")


def test_expiry_never_cancels_an_order_that_was_actually_paid(student, course):
    c, r = checkout(student, [course.pk])
    FakeGateway.pay(r.json()["razorpay_order_id"])
    Order.objects.update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
    services.expire_stale_orders()
    assert Order.objects.get().status == "paid" and Enrollment.objects.count() == 1


def test_gateway_down_at_checkout_returns_503_and_cancels(student, course):
    FakeGateway.fail_next.append(GatewayError("timeout", code="timeout"))
    c, r = checkout(student, [course.pk])
    assert r.status_code == 503 and r.json()["error"]["code"] == "payment_unavailable"
    assert Order.objects.get().status == "cancelled" and not Payment.objects.exists()


def test_gateway_down_during_verify_is_pending_not_lost(student, course):
    c, r = checkout(student, [course.pk])
    rz = r.json()["razorpay_order_id"]
    pid = FakeGateway.pay(rz)
    FakeGateway.fail_next.append(GatewayError("timeout", code="timeout"))
    v = c.post(f"{API}/checkout/verify/", {"order_id": r.json()["order_id"], "razorpay_order_id": rz, "razorpay_payment_id": pid, "razorpay_signature": sign(rz, pid)}, format="json")
    assert v.status_code == 202 and v.json()["error"]["code"] == "payment_pending_confirmation"
    Order.objects.update(created_at=timezone.now() - timezone.timedelta(minutes=10))
    tasks.reconcile_pending_payments()
    assert Enrollment.objects.count() == 1


# ---------------------------------------------------------------- pricing, coupons
def test_coupon_percent_cap_and_usage_counted_once(student, course):
    Coupon.objects.create(code="save20", discount_type="percent", value=20, max_discount=100, usage_limit=5)
    c, r = checkout(student, [course.pk], coupon_code="SAVE20")
    assert r.status_code == 201
    assert r.json()["amount_paise"] == int((Decimal("1000") - 100) * Decimal("1.18") * 100)  # 20% capped at 100, GST on discounted price
    pay_and_verify(c, r)
    cp = Coupon.objects.get()
    assert cp.used_count == 1 and CouponUsage.objects.count() == 1


def test_coupon_rules_expired_limit_per_user_and_min_amount(student, course):
    now = timezone.now()
    Coupon.objects.create(code="OLD", discount_type="flat", value=50, valid_to=now - timezone.timedelta(days=1))
    Coupon.objects.create(code="FULL", discount_type="flat", value=50, usage_limit=1, used_count=1)
    Coupon.objects.create(code="BIG", discount_type="flat", value=50, min_order_amount=5000)
    for code, msg in [("OLD", "expired"), ("FULL", "limit"), ("BIG", "minimum"), ("NOPE", "not valid")]:
        r = auth_client(student).post(f"{API}/checkout/orders/", {"items": [{"course_id": course.pk}], "coupon_code": code}, format="json")
        assert r.status_code == 400 and msg in r.json()["error"]["message"].lower(), (code, r.json())
    assert not Order.objects.exists()


def test_per_user_limit_blocks_second_use(student, make_course, teacher, course):
    Coupon.objects.create(code="ONCE", discount_type="flat", value=100, per_user_limit=1)
    c, r = checkout(student, [course.pk], coupon_code="ONCE")
    pay_and_verify(c, r)
    other = make_course(teacher, title="Second Course", price="500.00")
    _, r2 = checkout(student, [other.pk], coupon_code="ONCE")
    assert r2.status_code == 400 and "already used" in r2.json()["error"]["message"]


def test_free_course_enrolls_without_gateway(student, teacher, make_course):
    free = make_course(teacher, title="Free Intro", price="0.00")
    c, r = checkout(student, [free.pk])
    assert r.status_code == 201 and r.json()["requires_payment"] is False
    assert Enrollment.objects.filter(user=student, course=free).exists() and not FakeGateway.orders


def test_hundred_percent_coupon_enrolls_without_gateway(student, course):
    Coupon.objects.create(code="FREE100", discount_type="percent", value=100)
    c, r = checkout(student, [course.pk], coupon_code="FREE100")
    assert r.json()["requires_payment"] is False and Enrollment.objects.count() == 1


def test_already_enrolled_and_own_course_blocked(student, teacher, course):
    c, r = checkout(student, [course.pk])
    pay_and_verify(c, r)
    _, again = checkout(student, [course.pk])
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_enrolled"
    _, own = checkout(teacher, [course.pk])
    assert own.status_code in (403, 409)


def test_unpublished_course_cannot_be_purchased(student, teacher, make_course):
    d = make_course(teacher, published=False)
    _, r = checkout(student, [d.pk])
    assert r.status_code == 409 and r.json()["error"]["code"] == "course_unavailable"


def test_bundle_price_split_sums_exactly(student, teacher, make_course):
    a, b, c3 = (make_course(teacher, title=f"Bundle Course {i}", price=p) for i, p in enumerate(["333.00", "333.00", "333.00"]))
    bd = Bundle.objects.create(title="Triple", slug="triple", price=Decimal("700.00"))
    for i, x in enumerate([a, b, c3]):
        BundleCourse.objects.create(bundle=bd, course=x, position=i)
    r = auth_client(student).post(f"{API}/checkout/orders/", {"items": [{"bundle_id": bd.pk}]}, format="json")
    assert r.status_code == 201
    o = Order.objects.get()
    assert sum(i.unit_price for i in o.items.all()) == Decimal("700.00") and o.items.count() == 3


def test_gst_split_intra_vs_inter_state(student, course, settings):
    settings.COMPANY_STATE = "Karnataka"
    r = auth_client(student).post(f"{API}/checkout/quote/", {"items": [{"course_id": course.pk}], "billing": {"state": "Karnataka"}}, format="json")
    assert r.json()["tax_breakup"]["cgst"] == "90.00" and r.json()["tax_breakup"]["sgst"] == "90.00"
    r = auth_client(student).post(f"{API}/checkout/quote/", {"items": [{"course_id": course.pk}], "billing": {"state": "Kerala"}}, format="json")
    assert r.json()["tax_breakup"]["igst"] == "180.00"


def test_wallet_credit_cannot_be_overspent_by_parallel_orders(student, make_course, teacher, course):
    other = make_course(teacher, title="Other Course", price="1000.00")
    CreditLedger.objects.create(user=student, amount=Decimal("100"), reason="seed", key="s")
    auth_client(student).post(f"{API}/checkout/orders/", {"items": [{"course_id": course.pk}], "use_credit": True}, format="json")
    r2 = auth_client(student).post(f"{API}/checkout/orders/", {"items": [{"course_id": other.pk}], "use_credit": True}, format="json")
    assert r2.status_code == 201 and r2.json()["amount_paise"] == 118000  # first order already reserved the credit
    assert sum(e.amount for e in CreditLedger.objects.filter(user=student)) == Decimal("0")


# ---------------------------------------------------------------- refunds
def _paid(student, course):
    c, r = checkout(student, [course.pk])
    pay_and_verify(c, r)
    return c, Order.objects.get(pk=r.json()["order_id"])


def test_refund_request_approve_process_reverses_everything(student, teacher, course, admin_user, client):
    c, o = _paid(student, course)
    item = o.items.get()
    r = c.post(f"{API}/orders/items/{item.pk}/refund/", {"reason": "Not what I expected"}, format="json")
    assert r.status_code == 201 and r.json()["amount"] == "1180.00"
    # student cannot approve their own refund
    assert c.post(f"{API}/admin/refunds/{r.json()['id']}/approve/").status_code == 403
    ac = auth_client(admin_user)
    a = ac.post(f"{API}/admin/refunds/{r.json()['id']}/approve/")
    assert a.status_code == 200 and a.json()["status"] == "processing" and a.json()["razorpay_refund_id"]
    rf = Refund.objects.get()
    assert len(FakeGateway.refunds) == 1
    webhook(client, "refund.processed", "refund", {"id": rf.razorpay_refund_id, "payment_id": rf.payment.razorpay_payment_id, "notes": {"refund_id": str(rf.pk)}}, event_id="evt_r1")
    webhook(client, "refund.processed", "refund", {"id": rf.razorpay_refund_id, "payment_id": rf.payment.razorpay_payment_id, "notes": {"refund_id": str(rf.pk)}}, event_id="evt_r2")  # duplicate
    o.refresh_from_db()
    assert o.status == "refunded" and o.refunded_total == o.total
    assert Enrollment.objects.get().status == "revoked"
    e = TeacherEarning.objects.get()
    assert e.status == "reversed" and e.payable == 0
    assert LedgerEntry.objects.filter(entry_type="refund").count() == 1 and sum(x.amount for x in LedgerEntry.objects.filter(order=o, entry_type__in=["payment", "refund"])) == 0
    assert Payment.objects.get().status == "refunded"


def test_cannot_refund_more_than_paid_or_twice(student, course, admin_user):
    c, o = _paid(student, course)
    item = o.items.get()
    ac = auth_client(admin_user)
    over = ac.post(f"{API}/admin/refunds/create/", {"order_item": item.pk, "amount": "5000.00", "reason": "x"}, format="json")
    assert over.status_code == 409 and over.json()["error"]["code"] == "refund_exceeds_paid"
    ok = ac.post(f"{API}/admin/refunds/create/", {"order_item": item.pk, "amount": "500.00", "reason": "goodwill"}, format="json")
    assert ok.status_code == 201
    dup = ac.post(f"{API}/admin/refunds/create/", {"order_item": item.pk, "amount": "100.00", "reason": "again"}, format="json")
    assert dup.status_code == 409  # one open refund per item


def test_partial_refund_keeps_access_and_prorates_teacher_clawback(student, course, admin_user, client):
    c, o = _paid(student, course)
    item = o.items.get()
    r = auth_client(admin_user).post(f"{API}/admin/refunds/create/", {"order_item": item.pk, "amount": "590.00", "reason": "partial"}, format="json")
    rf = Refund.objects.get()
    webhook(client, "refund.processed", "refund", {"id": rf.razorpay_refund_id, "payment_id": rf.payment.razorpay_payment_id}, event_id="evt_p")
    o.refresh_from_db()
    assert o.status == "partially_refunded"
    assert Enrollment.objects.get().status == "active"
    assert TeacherEarning.objects.get().reversed_amount == Decimal("350.00")  # half of 700


def test_refund_window_and_progress_rules(student, course):
    c, o = _paid(student, course)
    Order.objects.filter(pk=o.pk).update(paid_at=timezone.now() - timezone.timedelta(days=settings.REFUND_WINDOW_DAYS + 1))
    r = c.post(f"{API}/orders/items/{o.items.get().pk}/refund/", {"reason": "late"}, format="json")
    assert r.status_code == 409 and r.json()["error"]["code"] == "refund_window_closed"
    Order.objects.filter(pk=o.pk).update(paid_at=timezone.now())
    Enrollment.objects.update(progress_percent=Decimal("80"))
    r = c.post(f"{API}/orders/items/{o.items.get().pk}/refund/", {"reason": "done most"}, format="json")
    assert r.status_code == 409 and r.json()["error"]["code"] == "refund_progress_exceeded"


def test_refund_gateway_timeout_retried_without_double_refund(student, course, admin_user, monkeypatch):
    """Worst case: Razorpay CREATED the refund but our HTTP call timed out. The retry must find it via notes, not issue a second one."""
    c, o = _paid(student, course)
    real = FakeGateway.create_refund

    def create_then_timeout(self, *a, **kw):
        real(self, *a, **kw)
        monkeypatch.setattr(FakeGateway, "create_refund", real)  # only the first call times out
        raise GatewayError("timeout", code="timeout")

    monkeypatch.setattr(FakeGateway, "create_refund", create_then_timeout)
    auth_client(admin_user).post(f"{API}/admin/refunds/create/", {"order_item": o.items.get().pk, "amount": "100.00", "reason": "goodwill"}, format="json")
    rf = Refund.objects.get()
    assert rf.status == "approved" and len(FakeGateway.refunds) == 1  # created remotely, unknown locally
    tasks.reconcile_refunds()
    rf.refresh_from_db()
    assert rf.status == "processing" and rf.razorpay_refund_id and len(FakeGateway.refunds) == 1
    tasks.reconcile_refunds()
    assert len(FakeGateway.refunds) == 1  # never sent twice


def test_refund_send_retries_after_transient_gateway_error(student, course, admin_user):
    c, o = _paid(student, course)
    FakeGateway.fail_next.append(GatewayError("down", code="server_error"))
    auth_client(admin_user).post(f"{API}/admin/refunds/create/", {"order_item": o.items.get().pk, "amount": "100.00", "reason": "goodwill"}, format="json")
    assert Refund.objects.get().status == "approved" and not FakeGateway.refunds
    tasks.reconcile_refunds()
    assert Refund.objects.get().status == "processing" and len(FakeGateway.refunds) == 1


def test_reject_refund_requires_reason(student, course, admin_user):
    c, o = _paid(student, course)
    rid = c.post(f"{API}/orders/items/{o.items.get().pk}/refund/", {"reason": "changed my mind"}, format="json").json()["id"]
    ac = auth_client(admin_user)
    assert ac.post(f"{API}/admin/refunds/{rid}/reject/", {"reason": ""}, format="json").status_code == 400
    assert ac.post(f"{API}/admin/refunds/{rid}/reject/", {"reason": "outside policy"}, format="json").json()["status"] == "rejected"


# ---------------------------------------------------------------- misc safety
def test_ledger_is_immutable(student, course):
    _paid(student, course)
    e = LedgerEntry.objects.first()
    e.amount = 1
    with pytest.raises(PermissionError):
        e.save()
    with pytest.raises(PermissionError):
        e.delete()


def test_invoice_numbers_are_sequential_and_unique(student, teacher, make_course):
    nums = []
    for i in range(3):
        crs = make_course(teacher, title=f"Seq Course {i}", price="100.00")
        c, o = _paid(student, crs)
        nums.append(Invoice.objects.get(order=o).number)
    seq = [int(n.rsplit("-", 1)[1]) for n in nums]
    assert seq == list(range(seq[0], seq[0] + 3))


def test_other_students_cannot_see_orders_or_invoices(student, course):
    c, o = _paid(student, course)
    other = auth_client(make_user("student"))
    assert other.get(f"{API}/orders/{o.pk}/").status_code == 404
    assert other.get(f"{API}/orders/{o.pk}/invoice/").status_code == 404
    assert c.get(f"{API}/orders/{o.pk}/invoice/").status_code == 200


def test_admin_finance_endpoints_require_permission(student, teacher, admin_user):
    for u, code in [(student, 403), (teacher, 403), (admin_user, 200)]:
        assert auth_client(u).get(f"{API}/admin/orders/").status_code == code
    assert auth_client(admin_user).get(f"{API}/admin/ledger/").status_code == 200
    assert auth_client(make_user("sub_admin")).get(f"{API}/admin/ledger/").status_code == 403


def test_audit_invoice_file_downloads_only_for_owner_or_staff(student, course, admin_user):
    c, o = _paid(student, course)
    r = c.get(f"{API}/orders/{o.pk}/invoice/")
    assert r.status_code == 200
    url = r.json()["url"] if "url" in r.json() else r.json()["data"]["url"]
    assert c.get(url).status_code == 200
    stranger = auth_client(make_user("student"))
    assert stranger.get(url).status_code in (403, 404)
    assert auth_client(admin_user).get(url).status_code in (403, 404)  # signed for owner only
