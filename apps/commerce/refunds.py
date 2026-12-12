"""Refund engine: request -> approve -> send to Razorpay -> (webhook | reconcile) -> finalise exactly once.
Cash refunded never exceeds what was actually paid for the item; the gateway call carries our refund id in notes so an
ambiguous timeout can be resolved by looking the refund up instead of issuing it twice."""
import logging
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.rbac.services import user_has_perm
from apps.site_config.services import refund_max_progress, refund_window_days

from . import pricing
from .gateway import GatewayError, get_gateway
from .models import CreditLedger, LedgerEntry, Order, OrderItem, Payment, Refund, RefundAttempt

logger = logging.getLogger(__name__)
q2 = pricing.q2
OPEN = ("requested", "approved", "processing")


def item_cash(item: OrderItem) -> Decimal:
    return q2(item.total - item.credit)


def refundable(item: OrderItem) -> Decimal:
    open_amt = sum((r.amount for r in item.refunds.filter(status__in=OPEN)), Decimal("0"))
    return q2(item_cash(item) - item.refunded_amount - open_amt)


def _payment_for(order: Order) -> Payment:
    p = order.payments.filter(status__in=["captured", "partially_refunded"]).order_by("-captured_at").first()
    if not p:
        raise ServiceError("This order has no captured payment to refund.", "no_payment", 409)
    return p


def _validate_amount(item: OrderItem, amount: Decimal):
    if amount <= 0:
        raise ServiceError("Refund amount must be positive.", "invalid_amount")
    if amount > refundable(item):
        raise ServiceError(f"At most {refundable(item)} can still be refunded for this item.", "refund_exceeds_paid", 409)


def _notify_finance(refund):
    try:
        from apps.engagement.notifications import notify_permission_holders

        notify_permission_holders("refund.approve", "refund_update", {"status": "requested", "amount": str(refund.amount), "order": refund.order.number}, dedupe_key=f"refund-req:{refund.pk}")
    except Exception:
        logger.exception("refund notification failed")


@transaction.atomic
def request_refund(user, item_id: int, reason: str) -> Refund:
    """Student-initiated request, governed by the refund window and the maximum-progress rule."""
    from apps.enrollments.models import Enrollment

    item = OrderItem.objects.select_for_update(of=("self",)).select_related("order", "course").filter(pk=item_id, order__user=user).first()
    if not item:
        raise NotFound()
    order = item.order
    if order.status not in ("paid", "partially_refunded") or not order.paid_at:
        raise ServiceError("Only paid orders can be refunded.", "order_not_paid", 409)
    if timezone.now() > order.paid_at + timedelta(days=refund_window_days()):
        raise ServiceError(f"The {refund_window_days()}-day refund window has passed.", "refund_window_closed", 409)
    enr = Enrollment.objects.filter(order_item=item).first()
    if enr and enr.progress_percent > refund_max_progress():
        raise ServiceError(f"Courses more than {refund_max_progress()}% complete are not eligible for a refund.", "refund_progress_exceeded", 409)
    if not reason.strip():
        raise ServiceError("Please tell us why you are requesting a refund.", "reason_required")
    amount = refundable(item)
    _validate_amount(item, amount)
    try:
        with transaction.atomic():
            r = Refund.objects.create(order=order, payment=_payment_for(order), order_item=item, amount=amount, reason=reason.strip()[:500], requested_by=user, revoke_access=True)
    except IntegrityError:
        raise Conflict("A refund for this item is already in progress.", "refund_in_progress")
    log_action(user, "refund.requested", r, amount=str(amount))
    transaction.on_commit(lambda: _notify_finance(r))
    return r


@transaction.atomic
def admin_initiate(actor, item_id: int, amount: Decimal, reason: str, *, revoke_access=True) -> Refund:
    if not user_has_perm(actor, "payment.refund"):
        raise Forbidden()
    item = OrderItem.objects.select_for_update(of=("self",)).select_related("order").filter(pk=item_id).first()
    if not item:
        raise NotFound()
    if item.order.status not in ("paid", "partially_refunded"):
        raise ServiceError("Only paid orders can be refunded.", "order_not_paid", 409)
    if not reason.strip():
        raise ServiceError("A reason is required.", "reason_required")
    amount = q2(amount)
    _validate_amount(item, amount)
    try:
        with transaction.atomic():
            r = Refund.objects.create(order=item.order, payment=_payment_for(item.order), order_item=item, amount=amount, reason=reason.strip()[:500], requested_by=actor,
                                      reviewed_by=actor, reviewed_at=timezone.now(), status="approved", revoke_access=revoke_access)
    except IntegrityError:
        raise Conflict("A refund for this item is already in progress.", "refund_in_progress")
    log_action(actor, "refund.initiated", r, amount=str(amount), reason=reason)
    transaction.on_commit(lambda: send_to_gateway(r.pk))
    return r


@transaction.atomic
def approve(actor, refund_id: int) -> Refund:
    if not user_has_perm(actor, "refund.approve"):
        raise Forbidden()
    r = Refund.objects.select_for_update().get(pk=refund_id)
    if r.status != "requested":
        raise Conflict("Only requested refunds can be approved.", "invalid_state")
    r.status, r.reviewed_by, r.reviewed_at = "approved", actor, timezone.now()
    r.save(update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"])
    log_action(actor, "refund.approved", r, amount=str(r.amount))
    transaction.on_commit(lambda: send_to_gateway(r.pk))
    return r


@transaction.atomic
def reject(actor, refund_id: int, reason: str) -> Refund:
    if not user_has_perm(actor, "refund.reject"):
        raise Forbidden()
    if not reason.strip():
        raise ServiceError("A reason is required.", "reason_required")
    r = Refund.objects.select_for_update().get(pk=refund_id)
    if r.status != "requested":
        raise Conflict("Only requested refunds can be rejected.", "invalid_state")
    r.status, r.reviewed_by, r.reviewed_at, r.reject_reason = "rejected", actor, timezone.now(), reason.strip()[:500]
    r.save()
    log_action(actor, "refund.rejected", r, reason=reason)
    _notify_user(r, "rejected")
    return r


def _notify_user(r: Refund, status: str):
    from apps.engagement.notifications import notify

    transaction.on_commit(lambda: notify(r.order.user, "refund_update", {"status": status, "amount": str(r.amount), "order": r.order.number}, dedupe_key=f"refund:{r.pk}:{status}"))


def send_to_gateway(refund_id: int) -> Refund:
    """Idempotent: a refund already carrying a Razorpay id is never sent again."""
    with transaction.atomic():
        r = Refund.objects.select_for_update(of=("self",)).select_related("payment", "order").get(pk=refund_id)
        if r.status != "approved" or r.razorpay_refund_id:
            return r
        pay = r.payment
        if not pay.razorpay_payment_id:
            r.status, r.failure_reason = "failed", "payment_missing"
            r.save()
            return r
        paise = pricing.to_paise(r.amount)
        other = sum(pricing.to_paise(x.amount) for x in Refund.objects.filter(payment=pay, status__in=["approved", "processing", "processed"]).exclude(pk=r.pk) if x.razorpay_refund_id or x.status == "processed")
        if paise + other > pay.amount_paise:
            r.status, r.failure_reason = "failed", "exceeds_payment"
            r.save()
            return r
        gw = get_gateway()
        try:
            # ambiguity guard: did an earlier attempt (timeout) actually create it at Razorpay?
            remote = next((x for x in gw.payment_refunds(pay.razorpay_payment_id) if str((x.get("notes") or {}).get("refund_id")) == str(r.pk)), None)
            if remote is None:
                remote = gw.create_refund(pay.razorpay_payment_id, paise, {"refund_id": str(r.pk), "order": r.order.number}, receipt=f"rf-{r.pk}")
            RefundAttempt.objects.create(refund=r, ok=True, response={"id": remote.get("id"), "status": remote.get("status"), "amount": remote.get("amount")})
            r.razorpay_refund_id, r.status = remote["id"], "processing"
            r.save(update_fields=["razorpay_refund_id", "status", "updated_at"])
        except GatewayError as e:
            RefundAttempt.objects.create(refund=r, ok=False, error=f"{e.code}: {str(e)[:200]}")
            if not e.retryable:
                r.status, r.failure_reason = "failed", f"{e.code}"[:300]
                r.save(update_fields=["status", "failure_reason", "updated_at"])
                _notify_user(r, "failed")
            return r  # retryable: stays approved, the reconcile task retries
    if remote.get("status") == "processed":
        finalise(r.pk, remote)
    return r


@transaction.atomic
def finalise(refund_id: int, remote: dict | None = None) -> Refund:
    """Apply ledger / order / earning / enrollment side effects exactly once when Razorpay reports the refund processed."""
    from apps.payouts.models import TeacherEarning

    r = Refund.objects.select_for_update(of=("self",)).select_related("order", "payment", "order_item").get(pk=refund_id)
    if r.finalised:
        return r
    if r.status in ("rejected", "cancelled"):
        return r
    order = Order.objects.select_for_update().get(pk=r.order_id)
    pay = Payment.objects.select_for_update().get(pk=r.payment_id)
    item = OrderItem.objects.select_for_update().get(pk=r.order_item_id)
    paise = pricing.to_paise(r.amount)
    r.status, r.processed_at, r.finalised = "processed", timezone.now(), True
    r.save()
    pay.refunded_paise = min(pay.refunded_paise + paise, pay.amount_paise)
    pay.status = "refunded" if pay.refunded_paise >= pay.amount_paise else "partially_refunded"
    pay.save(update_fields=["refunded_paise", "status", "updated_at"])
    order.refunded_total = min(q2(order.refunded_total + r.amount), order.total)
    order.status = "refunded" if order.refunded_total >= order.total else "partially_refunded"
    order.save(update_fields=["refunded_total", "status", "updated_at"])
    item.refunded_amount = min(q2(item.refunded_amount + r.amount), item_cash(item))
    item.save(update_fields=["refunded_amount"])
    cash = item_cash(item)
    ratio = (r.amount / cash) if cash > 0 else Decimal("0")
    LedgerEntry.objects.get_or_create(key=f"refund:{r.pk}", defaults={"entry_type": "refund", "amount": -r.amount, "currency": pay.currency, "order": order, "payment": pay,
                                                                        "refund": r, "description": "Refund processed"})
    if item.tax > 0:
        LedgerEntry.objects.get_or_create(key=f"taxrev:{r.pk}", defaults={"entry_type": "tax_reversed", "amount": -q2(item.tax * ratio), "currency": pay.currency, "order": order,
                                                                            "payment": pay, "refund": r, "description": "GST reversed"})
    e = TeacherEarning.objects.select_for_update().filter(order_item=item).first()
    if e:
        claw = min(q2(e.teacher_amount * ratio), e.teacher_amount - e.reversed_amount)
        e.reversed_amount += claw
        if e.reversed_amount >= e.teacher_amount and e.status in ("pending", "available"):
            e.status = "reversed"
        e.save()  # paid/locked earnings keep their status; `payable` goes negative and is netted against the next payout
    fully = item.refunded_amount >= cash
    if fully and item.credit > 0:
        CreditLedger.objects.get_or_create(key=f"refund-credit:{item.pk}", defaults={"user": order.user, "amount": item.credit, "reason": "Credit returned on refund", "order": order})
    if r.revoke_access and fully:
        from apps.enrollments import services as enrollments
        from apps.enrollments.models import Enrollment

        enr = Enrollment.objects.filter(order_item=item, status="active").first()
        if enr:
            enrollments.revoke(None, enr, reason="Refunded", status="revoked")
    log_action(None, "refund.processed", r, amount=str(r.amount), order=order.number)
    _notify_user(r, "processed")
    return r


@transaction.atomic
def mark_refund_failed(refund_id: int, reason: str):
    r = Refund.objects.select_for_update().get(pk=refund_id)
    if r.finalised or r.status in ("processed", "failed", "rejected", "cancelled"):
        return r
    r.status, r.failure_reason = "failed", reason[:300]
    r.save()
    log_action(None, "refund.failed", r, reason=reason)
    _notify_user(r, "failed")
    return r
