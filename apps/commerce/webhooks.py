"""Razorpay webhook processing. The HTTP view verifies the HMAC over the RAW body, stores the event (unique event id = idempotency),
and processes it; processing failures are kept and retried by a periodic task, so Razorpay's retries are always answered quickly."""
import json
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import refunds
from .gateway import get_gateway
from .models import Payment, Refund, WebhookEvent
from .services import PaymentMismatch, mark_captured, mark_failed

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 8


def _redact(payload: dict) -> dict:
    """Drop customer PII (email/contact/card/vpa/bank) before storing."""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items() if k not in {"email", "contact", "card", "vpa", "bank", "wallet", "card_id", "upi", "acquirer_data", "customer_id"}}
        if isinstance(x, list):
            return [walk(i) for i in x]
        return x
    return walk(payload)


def receive(raw_body: bytes, signature: str, header_event_id: str = ""):
    """Returns (http_status, message)."""
    gw = get_gateway()
    if not gw.verify_webhook_signature(raw_body, signature):
        return 400, "invalid_signature"
    try:
        payload = json.loads(raw_body)
    except ValueError:
        return 400, "invalid_json"
    event_type = payload.get("event", "")
    ent = payload.get("payload", {})
    pay_e = (ent.get("payment") or {}).get("entity", {})
    ref_e = (ent.get("refund") or {}).get("entity", {})
    ord_e = (ent.get("order") or {}).get("entity", {})
    # Razorpay sends X-Razorpay-Event-Id; fall back to a deterministic id so retries of the same event still dedupe
    event_id = header_event_id or f"{event_type}:{ref_e.get('id') or pay_e.get('id') or ord_e.get('id')}:{payload.get('created_at')}"
    try:
        with transaction.atomic():
            ev = WebhookEvent.objects.create(event_id=event_id[:80], event_type=event_type[:60], payload=_redact(payload),
                                             razorpay_order_id=(pay_e.get("order_id") or ord_e.get("id") or "")[:40], razorpay_payment_id=(pay_e.get("id") or ref_e.get("payment_id") or "")[:40])
    except IntegrityError:
        ev = WebhookEvent.objects.get(event_id=event_id[:80])
        if ev.status in ("processed", "ignored"):
            return 200, "duplicate"
    process(ev.pk)
    return 200, "ok"


def process(event_pk: int):
    with transaction.atomic():
        ev = WebhookEvent.objects.select_for_update().get(pk=event_pk)
        if ev.status in ("processed", "ignored"):
            return ev
        ev.attempts += 1
        ev.save(update_fields=["attempts", "updated_at"])
    try:
        outcome = _dispatch(ev)
        ev.status = "ignored" if outcome == "ignored" else "processed"
        ev.processed_at, ev.last_error = timezone.now(), ""
    except _NotYetResolvable as e:
        # out-of-order delivery (e.g. payment.captured before we stored the Payment row): retry later
        ev.status, ev.last_error = ("failed", str(e)[:300])
    except PaymentMismatch as e:
        ev.status, ev.last_error = "failed", f"mismatch:{e.why}"
        ev.attempts = MAX_ATTEMPTS  # a mismatch will not fix itself: stop retrying, leave for finance review
    except Exception as e:
        logger.exception("webhook processing failed")
        ev.status, ev.last_error = "failed", f"{e.__class__.__name__}"
    ev.save()
    return ev


class _NotYetResolvable(Exception):
    pass


def _dispatch(ev: WebhookEvent) -> str:
    ent = ev.payload.get("payload", {})
    t = ev.event_type
    if t in ("payment.captured", "payment.authorized", "payment.failed", "order.paid"):
        gp = (ent.get("payment") or {}).get("entity", {})
        rz_order = gp.get("order_id") or (ent.get("order") or {}).get("entity", {}).get("id")
        pay = Payment.objects.filter(razorpay_order_id=rz_order).first()
        if not pay:
            raise _NotYetResolvable("payment_row_not_found")
        # Never trust the webhook body for state: re-fetch the payment from Razorpay before acting
        gw = get_gateway()
        live = gw.fetch_payment(gp["id"]) if gp.get("id") else None
        if live is None:
            raise _NotYetResolvable("no_payment_entity")
        if t == "payment.failed" or live["status"] == "failed":
            mark_failed(pay.pk, live)
        elif live["status"] == "authorized":
            live = gw.capture_payment(live["id"], pay.amount_paise, pay.currency)
            mark_captured(pay.pk, live, source="webhook")
        elif live["status"] == "captured":
            mark_captured(pay.pk, live, source="webhook")
        return "ok"
    if t in ("refund.processed", "refund.failed", "refund.created"):
        re_ = (ent.get("refund") or {}).get("entity", {})
        refund = Refund.objects.filter(razorpay_refund_id=re_.get("id")).first()
        if not refund:
            local_id = (re_.get("notes") or {}).get("refund_id")
            refund = Refund.objects.filter(pk=local_id).first() if str(local_id).isdigit() else None
            if refund and not refund.razorpay_refund_id:
                Refund.objects.filter(pk=refund.pk, razorpay_refund_id__isnull=True).update(razorpay_refund_id=re_.get("id"), status="processing")
        if not refund:
            # refund made directly in the Razorpay dashboard: record for reconciliation, nothing to apply automatically
            from .models import ReconciliationLog

            ReconciliationLog.objects.get_or_create(kind="refund", reference=re_.get("id", ""), defaults={"outcome": "mismatch", "detail": {"reason": "unknown_refund", "event": t}})
            return "ignored"
        if t == "refund.processed":
            refunds.finalise(refund.pk)
        elif t == "refund.failed":
            refunds.mark_refund_failed(refund.pk, "gateway_reported_failure")
        return "ok"
    return "ignored"


def retry_failed(limit=100):
    n = 0
    for ev in WebhookEvent.objects.filter(status="failed", attempts__lt=MAX_ATTEMPTS).order_by("created_at")[:limit]:
        process(ev.pk)
        n += 1
    return n
