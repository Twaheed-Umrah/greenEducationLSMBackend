"""Checkout, payment capture and fulfilment.

Invariants
* Prices are always recomputed server-side (pricing.quote); the client sends only item ids / codes.
* The three confirmation paths (browser verify, webhook, reconciliation) all funnel into `mark_captured`, which is idempotent: it locks the
  Payment/Order rows and re-validates amount, currency and order linkage against the gateway before recording anything.
* Fulfilment (`fulfill_order`) is idempotent via Order.fulfilled_at under a row lock plus unique constraints on enrollment/earning/ledger/usage
  rows, so duplicate webhooks, retries and concurrent calls can never double enrol, double pay a teacher or double count a coupon.
* Money is recorded before side effects; notifications/invoice PDFs run after commit and can never reverse a payment.
"""
import hashlib
import logging
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError

from . import pricing
from .gateway import GatewayError, GatewayNotConfigured, get_gateway
from .models import (CartItem, Coupon, CouponUsage, CreditLedger, Invoice, InvoiceSequence, LedgerEntry, Order, OrderItem, Payment, PaymentAttempt, Referral,
                     ReferralCode, ReconciliationLog)

logger = logging.getLogger(__name__)
ORDER_TTL_MINUTES = 30
ZERO = Decimal("0")
q2 = pricing.q2


def _safe_payment_payload(gp: dict) -> dict:
    """Keep only non-sensitive gateway fields (no card/vpa/email/contact data)."""
    keep = ("id", "order_id", "amount", "currency", "status", "method", "captured", "error_code", "error_description", "error_reason", "created_at")
    return {k: gp.get(k) for k in keep if k in gp}


# ----------------------------------------------------------------------------- checkout
def _cart_hash(user, q: pricing.Quote, use_credit: bool) -> str:
    parts = sorted(f"{l.course.pk}:{l.recipient.pk}:{l.unit_price}:{l.discount}" for l in q.lines)
    raw = "|".join([str(user.pk), *parts, q.coupon_code, q.referral_code, str(use_credit), str(q.total), str(q.credit_applied)])
    return hashlib.sha256(raw.encode()).hexdigest()


def _order_number() -> str:
    return f"ORD-{timezone.now():%y%m%d}-{secrets.token_hex(4).upper()}"


def _release_credit(order: Order, reason: str):
    if order.credit_applied > 0:
        CreditLedger.objects.get_or_create(key=f"order-credit-release:{order.pk}", defaults={"user": order.user, "amount": order.credit_applied, "reason": reason, "order": order})


def _lock_user_balance(user):
    from apps.accounts.models import User

    User.objects.select_for_update().get(pk=user.pk)  # serialises concurrent credit spends per user


@transaction.atomic
def _create_local_order(user, q: pricing.Quote, billing: dict, use_credit: bool) -> Order:
    if use_credit and q.credit_applied > 0:
        _lock_user_balance(user)
        if pricing.credit_balance(user) < q.credit_applied:
            raise Conflict("Your credit balance changed. Please review your order.", "credit_changed")
    order = Order.objects.create(user=user, number=_order_number(), subtotal=q.subtotal, discount_total=q.discount_total, credit_applied=q.credit_applied,
                                 tax_total=q.tax_total, total=q.total, currency=q.currency, coupon=q.coupon, coupon_code=(q.coupon.code if q.coupon else ""),
                                 referral_code=q.referral_code, billing=billing, tax_breakup=q.tax_breakup, cart_hash=_cart_hash(user, q, use_credit),
                                 expires_at=timezone.now() + timedelta(minutes=ORDER_TTL_MINUTES))
    for l in q.lines:
        OrderItem.objects.create(order=order, course=l.course, bundle=l.bundle, title=l.course.title, teacher=l.course.teacher, list_price=l.list_price,
                                 unit_price=l.unit_price, discount=l.discount, credit=l.credit, tax=l.tax, total=l.total,
                                 recipient=l.recipient if l.recipient.pk != user.pk else None)
    if q.credit_applied > 0:
        CreditLedger.objects.create(user=user, amount=-q.credit_applied, reason="Applied to order", key=f"order-credit:{order.pk}", order=order)
    return order


def _clean_billing(b: dict) -> dict:
    b = b or {}
    out = {k: str(b.get(k, ""))[:200] for k in ("name", "address", "city", "state", "pincode", "country", "gstin")}
    g = out["gstin"].strip().upper()
    if g and not __import__("re").fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        raise ServiceError("GSTIN format is invalid.", "invalid_gstin")
    out["gstin"] = g
    return out


def start_checkout(user, items, *, coupon_code="", referral_code="", use_credit=False, billing=None, country=""):
    """Create (or idempotently reuse) a pending order and its Razorpay order. Free / fully-credited orders are fulfilled immediately."""
    billing = _clean_billing(billing)
    q = pricing.quote(user, items, coupon_code=coupon_code, referral_code=referral_code, use_credit=use_credit, billing=billing, country=country)
    h = _cart_hash(user, q, use_credit)
    existing = Order.objects.filter(user=user, cart_hash=h, status="pending", expires_at__gt=timezone.now()).first()
    if existing:
        pay = existing.payments.order_by("-id").first()
        return existing, pay, q
    try:
        order = _create_local_order(user, q, billing, use_credit)
    except IntegrityError:  # concurrent identical request created it first
        existing = Order.objects.get(user=user, cart_hash=h, status="pending")
        return existing, existing.payments.order_by("-id").first(), q
    if q.total == 0:
        _settle_zero_order(order)
        order.refresh_from_db()
        return order, None, q
    try:
        gw = get_gateway()
        rz = gw.create_order(pricing.to_paise(q.total), q.currency, order.number, {"order_id": str(order.pk), "user_id": str(user.pk)})
    except GatewayNotConfigured:
        _cancel_order(order, "gateway_not_configured")
        raise ServiceError("Online payments are not available right now.", "payment_unavailable", 503)
    except GatewayError as e:
        logger.warning("razorpay order creation failed for %s: %s", order.number, e.code)
        _cancel_order(order, "gateway_error")
        raise ServiceError("We could not start the payment. Please try again.", "payment_unavailable", 503)
    pay = Payment.objects.create(order=order, razorpay_order_id=rz["id"], amount_paise=pricing.to_paise(q.total), currency=q.currency)
    log_action(user, "order.created", order, total=str(order.total))
    return order, pay, q


def _cancel_order(order: Order, reason: str):
    with transaction.atomic():
        o = Order.objects.select_for_update().get(pk=order.pk)
        if o.status != "pending":
            return False
        o.status = "cancelled"
        o.save(update_fields=["status", "updated_at"])
        _release_credit(o, f"Released: {reason}")
        Payment.objects.filter(order=o, status__in=["created", "authorized"]).update(status="failed", error_description=reason[:300])
    return True


def cancel_pending_order(user, order_id):
    o = Order.objects.filter(pk=order_id, user=user).first()
    if not o:
        raise NotFound()
    # never cancel something the gateway may have already captured
    if o.status == "pending":
        try:
            reconcile_order(o)
        except Exception:
            logger.exception("reconcile before cancel failed")
        o.refresh_from_db()
    if o.status != "pending":
        raise Conflict("This order can no longer be cancelled.", "order_not_pending")
    _cancel_order(o, "cancelled_by_user")
    return o


@transaction.atomic
def _settle_zero_order(order: Order):
    """Total is zero (free courses, 100% discount or fully covered by credit): no gateway involved."""
    o = Order.objects.select_for_update().get(pk=order.pk)
    if o.status == "pending":
        o.status, o.paid_at = "paid", timezone.now()
        o.save(update_fields=["status", "paid_at", "updated_at"])
    transaction.on_commit(lambda: _fulfill_safely(o.pk))


# ----------------------------------------------------------------------------- confirmation
class PaymentMismatch(ServiceError):
    def __init__(self, why):
        super().__init__("Payment details did not match the order.", "payment_mismatch", 400)
        self.why = why


def validate_gateway_payment(payment: Payment, gp: dict):
    if gp.get("order_id") != payment.razorpay_order_id:
        raise PaymentMismatch("order_id")
    if int(gp.get("amount", -1)) != payment.amount_paise:
        raise PaymentMismatch("amount")
    if (gp.get("currency") or "") != payment.currency:
        raise PaymentMismatch("currency")


def verify_payment(user, order_id, rp_order_id, rp_payment_id, signature):
    """Browser callback. The signature proves the three ids came from Razorpay's checkout; we still re-fetch the payment from the gateway."""
    order = Order.objects.filter(pk=order_id, user=user).first()
    if not order:
        raise NotFound()
    pay = Payment.objects.filter(order=order, razorpay_order_id=rp_order_id).first()
    if not pay:
        raise ServiceError("Payment details did not match the order.", "payment_mismatch")
    gw = get_gateway()
    if not gw.verify_payment_signature(rp_order_id, rp_payment_id, signature):
        log_action(user, "payment.signature_invalid", order, razorpay_order_id=rp_order_id)
        raise ServiceError("Payment signature could not be verified.", "invalid_signature", 400)
    if order.status == "paid":
        return order, pay  # already confirmed (double click / webhook arrived first)
    try:
        gp = gw.fetch_payment(rp_payment_id)
    except GatewayError as e:
        # signature is valid but we cannot confirm right now: webhook/reconciliation will finish the job
        logger.warning("fetch_payment failed during verify: %s", e.code)
        raise ServiceError("Your payment is being confirmed. You will be enrolled shortly.", "payment_pending_confirmation", 202)
    validate_gateway_payment(pay, gp)
    if gp["status"] == "authorized":
        try:
            gp = gw.capture_payment(rp_payment_id, pay.amount_paise, pay.currency)
        except GatewayError:
            raise ServiceError("Your payment is being confirmed. You will be enrolled shortly.", "payment_pending_confirmation", 202)
    if gp["status"] == "captured":
        mark_captured(pay.pk, gp, source="verify", signature=signature)
    elif gp["status"] == "failed":
        mark_failed(pay.pk, gp)
        raise ServiceError("The payment failed. You have not been charged.", "payment_failed", 402)
    else:
        raise ServiceError("Your payment is still being processed.", "payment_pending_confirmation", 202)
    order.refresh_from_db()
    return order, pay


def mark_captured(payment_id: int, gp: dict, *, source: str, signature: str = ""):
    """Record a captured payment exactly once, then fulfil. Safe to call from verify, webhook and reconciliation concurrently."""
    with transaction.atomic():
        pay = Payment.objects.select_for_update().get(pk=payment_id)
        order = Order.objects.select_for_update().get(pk=pay.order_id)
        validate_gateway_payment(pay, gp)
        gp_id = gp["id"]
        if pay.status in ("captured", "refunded", "partially_refunded") and pay.razorpay_payment_id == gp_id:
            first_time = False
        elif pay.razorpay_payment_id and pay.razorpay_payment_id != gp_id and pay.status in ("captured", "refunded", "partially_refunded"):
            # a second, different payment succeeded against an already-paid order: never enrol twice, flag for refund
            ReconciliationLog.objects.get_or_create(kind="payment", reference=gp_id, defaults={"outcome": "duplicate_payment", "detail": {"order": order.number, "kept": pay.razorpay_payment_id}})
            transaction.on_commit(lambda: _alert_finance("duplicate_payment", order.number, gp_id))
            return pay
        else:
            first_time = True
            pay.razorpay_payment_id = gp_id
            pay.status, pay.method = "captured", (gp.get("method") or "")[:20]
            pay.captured_at = pay.verified_at = timezone.now()
            if signature:
                pay.razorpay_signature = signature
            pay.error_code = pay.error_description = ""
            pay.raw_response = _safe_payment_payload(gp)
            pay.save()
            PaymentAttempt.objects.get_or_create(payment=pay, razorpay_payment_id=gp_id, status="captured", defaults={"method": pay.method, "raw_response": pay.raw_response})
            LedgerEntry.objects.get_or_create(key=f"payment:{gp_id}", defaults={"entry_type": "payment", "amount": Decimal(pay.amount_paise) / 100, "currency": pay.currency,
                                                                                  "order": order, "payment": pay, "description": f"Payment captured via {source}"})
            if order.tax_total > 0:
                LedgerEntry.objects.get_or_create(key=f"tax:{gp_id}", defaults={"entry_type": "tax_collected", "amount": order.tax_total, "currency": pay.currency, "order": order,
                                                                                  "payment": pay, "description": "GST collected"})
        if order.status in ("pending", "failed", "cancelled"):
            if order.status == "cancelled" and CreditLedger.objects.filter(key=f"order-credit-release:{order.pk}").exists():
                # late capture after the order was cancelled/expired: the customer paid, so honour it and re-spend the credit that was released
                CreditLedger.objects.get_or_create(key=f"order-credit-reapply:{order.pk}", defaults={
                    "user": order.user, "amount": -order.credit_applied, "reason": "Re-applied after late payment", "order": order})
            order.status, order.paid_at = "paid", order.paid_at or timezone.now()
            order.save(update_fields=["status", "paid_at", "updated_at"])
        transaction.on_commit(lambda: _fulfill_safely(order.pk))
    if first_time:
        log_action(None, "payment.captured", pay, source=source, order=order.number)
    return pay


def mark_failed(payment_id: int, gp: dict):
    """Record a failed attempt. Never downgrades a captured payment (events can arrive out of order)."""
    with transaction.atomic():
        pay = Payment.objects.select_for_update().get(pk=payment_id)
        PaymentAttempt.objects.get_or_create(payment=pay, razorpay_payment_id=gp.get("id"), status="failed",
                                             defaults={"method": (gp.get("method") or "")[:20], "error_code": (gp.get("error_code") or "")[:60],
                                                       "error_description": (gp.get("error_description") or "")[:300], "raw_response": _safe_payment_payload(gp)})
        if pay.status in ("captured", "refunded", "partially_refunded"):
            return pay
        pay.status = "failed"
        pay.error_code, pay.error_description = (gp.get("error_code") or "")[:60], (gp.get("error_description") or "")[:300]
        pay.save(update_fields=["status", "error_code", "error_description", "updated_at"])
        # the order stays pending: Razorpay lets the customer retry against the same gateway order until it expires
        from apps.engagement.notifications import notify

        order = pay.order
        transaction.on_commit(lambda: notify(order.user, "payment_failed", {"order": order.number}, dedupe_key=f"payfail:{gp.get('id')}"))
    return pay


def _alert_finance(kind, order_number, ref):
    try:
        from apps.engagement.notifications import notify_permission_holders

        notify_permission_holders("finance.reconcile", "ticket_reply", {"ticket": f"{kind}: order {order_number} ({ref})"}, dedupe_key=f"{kind}:{ref}")
    except Exception:
        logger.exception("finance alert failed")


def _fulfill_safely(order_id):
    try:
        fulfill_order(order_id)
    except Exception:
        # money is already recorded; the reconcile task re-attempts unfulfilled paid orders
        logger.exception("fulfilment failed for order %s", order_id)


# ----------------------------------------------------------------------------- fulfilment
def _fiscal_scope():
    d = timezone.localdate()
    y = d.year if d.month >= 4 else d.year - 1
    return f"{settings.INVOICE_PREFIX}-{y}-{str(y + 1)[2:]}"


def next_invoice_number() -> str:
    scope = _fiscal_scope()
    InvoiceSequence.objects.get_or_create(scope=scope)
    seq = InvoiceSequence.objects.select_for_update().get(scope=scope)
    seq.last_number += 1
    seq.save(update_fields=["last_number"])
    return f"{scope}-{seq.last_number:06d}"


def create_invoice(order: Order) -> Invoice:
    """Gapless per-fiscal-year numbering (row-locked sequence); one invoice per order."""
    existing = getattr(order, "invoice", None) if Invoice.objects.filter(order=order).exists() else None
    if existing:
        return existing
    lines = [{"title": i.title, "unit_price": str(i.unit_price), "discount": str(i.discount), "tax": str(i.tax), "total": str(i.total)} for i in order.items.all()]
    billing = {**order.billing, "email": order.user.email, "customer": order.user.name}
    return Invoice.objects.create(order=order, number=next_invoice_number(), billing=billing, lines=lines, tax_breakup=order.tax_breakup, subtotal=order.subtotal,
                                  discount_total=order.discount_total, tax_total=order.tax_total, total=order.total)


def _commission_for(teacher) -> Decimal:
    from apps.site_config.services import default_commission

    tp = getattr(teacher, "teacher_profile", None)
    return Decimal(tp.commission_percent) if tp and tp.commission_percent is not None else Decimal(default_commission())


def fulfill_order(order_id: int):
    from apps.enrollments import services as enrollments
    from apps.engagement.notifications import notify
    from apps.payouts.models import TeacherEarning

    with transaction.atomic():
        order = Order.objects.select_for_update().select_related("user").get(pk=order_id)
        if order.status not in ("paid", "partially_refunded") or order.fulfilled_at:
            return order
        now = timezone.now()
        notifications, teacher_ids = [], {}
        for item in order.items.select_related("course", "teacher", "recipient"):
            student = item.recipient or order.user
            source = "gift" if item.recipient_id else ("free" if item.total == 0 else "purchase")
            enrollments.enroll(student, item.course, source, order_item=item, allow_unpublished=True)
            notifications.append((student, "enrollment_confirmed", {"course": item.title}, f"enroll:{order.pk}:{item.pk}"))
            sale = q2(item.unit_price - item.discount)
            pct = _commission_for(item.teacher)
            fee = q2(sale * pct / 100)
            TeacherEarning.objects.get_or_create(order_item=item, defaults={
                "teacher": item.teacher, "course": item.course, "sale_amount": sale, "platform_percent": pct, "platform_fee": fee, "teacher_amount": sale - fee,
                "available_at": now + timedelta(days=settings.EARNING_HOLD_DAYS), "buyer_country": (order.billing.get("country") or "")[:2].upper()})
            teacher_ids.setdefault(item.teacher_id, item.course.title)
        if order.coupon_id:
            c = Coupon.objects.select_for_update().get(pk=order.coupon_id)
            _, created = CouponUsage.objects.get_or_create(coupon=c, order=order, defaults={"user": order.user, "amount": order.discount_total})
            if created:
                Coupon.objects.filter(pk=c.pk).update(used_count=F("used_count") + 1)
        _referral_reward(order)
        create_invoice(order)
        CartItem.objects.filter(cart__user=order.user, course_id__in=order.items.values("course_id")).delete()
        order.fulfilled_at = now
        order.save(update_fields=["fulfilled_at", "updated_at"])
        if order.total > 0:
            notifications.append((order.user, "payment_success", {"amount": f"{order.currency} {order.total}", "order": order.number}, f"paid:{order.pk}"))
        from apps.accounts.models import User

        for tid, title in teacher_ids.items():
            notifications.append((User.objects.get(pk=tid), "new_enrollment_teacher", {"course": title}, f"sale:{order.pk}:{tid}"))

        def _after():
            for u, key, ctx, dk in notifications:
                try:
                    notify(u, key, ctx, dedupe_key=dk)
                except Exception:
                    logger.exception("notification failed")
            try:
                from .tasks import render_invoice_pdf

                render_invoice_pdf.delay(order.pk)
            except Exception:
                logger.exception("invoice pdf queue failed")

        transaction.on_commit(_after)
    log_action(None, "order.fulfilled", order, number=order.number)
    return order


def _referral_reward(order: Order):
    """First paid purchase by a referred user rewards the referrer once (idempotent by key)."""
    if not order.referral_code or order.total <= 0:
        return
    rc = ReferralCode.objects.filter(code=order.referral_code).select_related("user").first()
    if not rc or rc.user_id == order.user_id:
        return
    ref, _ = Referral.objects.get_or_create(referee=order.user, defaults={"referrer": rc.user, "code": rc.code})
    if ref.status != "pending":
        return
    amt = q2(Decimal(str(settings.REFERRAL_REFERRER_CREDIT)))
    CreditLedger.objects.get_or_create(key=f"referral:{order.user_id}", defaults={"user": ref.referrer, "amount": amt, "reason": "Referral reward", "order": order})
    ref.status, ref.rewarded_order = "rewarded", order
    ref.save(update_fields=["status", "rewarded_order", "updated_at"])


# ----------------------------------------------------------------------------- reconciliation of a single order
def reconcile_order(order: Order) -> str:
    """Ask Razorpay what really happened to this order's payments and converge local state."""
    gw = get_gateway()
    outcome = "unchanged"
    for pay in order.payments.exclude(status__in=["captured", "refunded", "partially_refunded"]):
        for gp in gw.order_payments(pay.razorpay_order_id):
            try:
                validate_gateway_payment(pay, gp)
            except PaymentMismatch:
                ReconciliationLog.objects.create(kind="payment", reference=gp.get("id", ""), outcome="mismatch", detail={"order": order.number})
                continue
            if gp["status"] == "authorized":
                try:
                    gp = gw.capture_payment(gp["id"], pay.amount_paise, pay.currency)
                except GatewayError:
                    continue
            if gp["status"] == "captured":
                mark_captured(pay.pk, gp, source="reconcile")
                ReconciliationLog.objects.create(kind="payment", reference=gp["id"], outcome="fixed", detail={"order": order.number})
                outcome = "captured"
            elif gp["status"] == "failed":
                mark_failed(pay.pk, gp)
    return outcome


def expire_stale_orders():
    """Cancel pending orders past their TTL, but only after confirming with the gateway that nothing was captured."""
    n = 0
    for o in Order.objects.filter(status="pending", expires_at__lt=timezone.now()).prefetch_related("payments")[:200]:
        try:
            if o.payments.exists() and reconcile_order(o) == "captured":
                continue
            if _cancel_order(o, "expired"):
                n += 1
        except GatewayError:
            logger.warning("skip expiring %s: gateway unreachable", o.number)
    return n
