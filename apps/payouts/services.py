"""Teacher earnings and payouts.

Earning lifecycle: pending (refund-hold window) -> available -> locked (inside a payout request) -> paid; or reversed (fully refunded before payout).
Refund clawbacks on earnings that are already locked/paid are tracked in `clawback_settled` and netted against the teacher's next payout, so money
is never lost or double counted. Every state change runs under row locks and is idempotent."""
from decimal import Decimal

from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.utils import timezone

from apps.accounts.models import TeacherProfile, User
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.engagement.notifications import notify
from apps.site_config.services import min_payout_amount, tds_rate

from .models import Payout, TeacherEarning

ZERO = Decimal("0.00")
OPEN = ("requested", "approved")
PAYABLE = ExpressionWrapper(F("teacher_amount") - F("reversed_amount"), output_field=DecimalField(max_digits=12, decimal_places=2))


def q2(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"))


def release_due_earnings(now=None) -> int:
    """Celery beat: pending earnings whose hold window has passed become available (fully reversed ones stay reversed)."""
    return TeacherEarning.objects.filter(status="pending", available_at__lte=now or timezone.now()).update(status="available", updated_at=timezone.now())


def clawback_debt(teacher) -> Decimal:
    """Refund clawbacks on already locked/paid earnings that have not been netted yet."""
    d = TeacherEarning.objects.filter(teacher=teacher, status__in=("locked", "paid")).aggregate(d=Sum(F("reversed_amount") - F("clawback_settled")))["d"]
    return q2(d or 0)


def balance(teacher) -> dict:
    rows = dict(TeacherEarning.objects.filter(teacher=teacher).values_list("status").annotate(t=Sum(PAYABLE)))
    g = lambda k: q2(rows.get(k) or 0)
    debt = clawback_debt(teacher)
    available = max(g("available") - debt, ZERO)
    return {"pending": g("pending"), "available": available, "locked": g("locked"), "paid": g("paid"), "clawback_pending": debt,
            "lifetime_earned": q2(sum((rows.get(k) or 0) for k in ("pending", "available", "locked", "paid"))),
            "min_payout": q2(min_payout_amount()), "open_payout": Payout.objects.filter(teacher=teacher, status__in=OPEN).values_list("id", flat=True).first()}


def mask(v: str) -> str:
    return ("*" * max(len(v) - 4, 0) + v[-4:]) if v else ""


def bank_snapshot(tp: TeacherProfile) -> dict:
    return {"account_name": tp.bank_account_name, "account_number": mask(tp.bank_account_number), "ifsc": tp.bank_ifsc, "pan": mask(tp.pan), "upi": bool(tp.upi_id)}


def request_payout(teacher: User) -> Payout:
    with transaction.atomic():
        User.objects.select_for_update().get(pk=teacher.pk)           # serialise concurrent requests by the same teacher
        tp = TeacherProfile.objects.get(user=teacher)
        if tp.approval_status != "approved" or teacher.status != "active":
            raise ServiceError("Your teacher account cannot request payouts.", "teacher_not_active", 403)
        if not (tp.bank_account_name and tp.bank_account_number and tp.bank_ifsc):
            raise ServiceError("Add your bank account details before requesting a payout.", "bank_details_missing", 400)
        if Payout.objects.filter(teacher=teacher, status__in=OPEN).exists():
            raise Conflict("You already have a payout in progress.", "payout_in_progress")
        earnings = list(TeacherEarning.objects.select_for_update().filter(teacher=teacher, status="available", available_at__lte=timezone.now()).order_by("id"))
        earnings = [e for e in earnings if e.payable > 0]
        debts = list(TeacherEarning.objects.select_for_update().filter(teacher=teacher, status__in=("locked", "paid")).exclude(reversed_amount=F("clawback_settled")).order_by("id"))
        debt = sum((e.reversed_amount - e.clawback_settled for e in debts), ZERO)
        gross = q2(sum((e.payable for e in earnings), ZERO) - debt)
        minimum = q2(min_payout_amount())
        if gross <= 0 or gross < minimum:
            raise ServiceError(f"The minimum payout is {minimum}. Your payable balance is {max(gross, ZERO)}.", "below_minimum", 400, {"available": str(max(gross, ZERO)), "minimum": str(minimum)})
        rate = q2(tds_rate())
        tds = q2(gross * rate / 100)
        by_course = {}
        for e in earnings:
            by_course[e.course_id] = by_course.get(e.course_id, ZERO) + e.payable
        payout = Payout.objects.create(
            teacher=teacher, gross_amount=gross, tds_rate=rate, tds_amount=tds, net_amount=gross - tds,
            statement={"earnings": [e.pk for e in earnings], "by_course": {str(k): str(v) for k, v in by_course.items()}, "clawback_netted": str(q2(debt)),
                       "clawbacks": [{"earning": e.pk, "amount": str(e.reversed_amount - e.clawback_settled)} for e in debts], "bank": bank_snapshot(tp)})
        TeacherEarning.objects.filter(pk__in=[e.pk for e in earnings]).update(status="locked", payout=payout, clawback_settled=F("reversed_amount"), updated_at=timezone.now())
        TeacherEarning.objects.filter(pk__in=[e.pk for e in debts]).update(clawback_settled=F("reversed_amount"), updated_at=timezone.now())
        log_action(teacher, "payout.request", payout, gross=str(gross), net=str(payout.net_amount), earnings=len(earnings))
    from apps.engagement.notifications import notify_permission_holders

    notify_permission_holders("payout.approve", "announcement", {"title": "New payout request", "body": f"{teacher.name} requested {payout.net_amount}."}, dedupe_key=f"payout-req:{payout.pk}")
    return payout


def _lock(payout_id) -> Payout:
    p = Payout.objects.select_for_update().select_related("teacher").filter(pk=payout_id).first()
    if not p:
        raise NotFound("Payout not found.")
    return p


def _release_earnings(p: Payout):
    """Give a rejected/failed payout's earnings back to the teacher and restore clawbacks that had been netted into it."""
    TeacherEarning.objects.filter(payout=p).update(status="available", payout=None, clawback_settled=ZERO, updated_at=timezone.now())
    for c in p.statement.get("clawbacks", []):
        TeacherEarning.objects.filter(pk=c["earning"]).update(clawback_settled=F("clawback_settled") - Decimal(c["amount"]))


def _notify(p: Payout, status: str):
    notify(p.teacher, "payout_update", {"status": status, "amount": str(p.net_amount)}, dedupe_key=f"payout:{p.pk}:{status}")


@transaction.atomic
def approve(actor, payout_id) -> Payout:
    p = _lock(payout_id)
    if p.status != "requested":
        raise Conflict(f"A {p.status} payout cannot be approved.", "invalid_transition")
    p.status, p.decided_by, p.decided_at = "approved", actor, timezone.now()
    p.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    log_action(actor, "payout.approve", p)
    _notify(p, "approved")
    return p


@transaction.atomic
def reject(actor, payout_id, reason: str) -> Payout:
    reason = (reason or "").strip()[:300]
    if not reason:
        raise ServiceError("A reason is required.", "reason_required", 400)
    p = _lock(payout_id)
    if p.status != "requested":
        raise Conflict(f"A {p.status} payout cannot be rejected.", "invalid_transition")
    p.status, p.reject_reason, p.decided_by, p.decided_at = "rejected", reason, actor, timezone.now()
    p.save(update_fields=["status", "reject_reason", "decided_by", "decided_at", "updated_at"])
    _release_earnings(p)
    log_action(actor, "payout.reject", p, reason=reason)
    _notify(p, "rejected")
    return p


@transaction.atomic
def mark_paid(actor, payout_id, reference: str) -> Payout:
    reference = (reference or "").strip()[:120]
    if not reference:
        raise ServiceError("The bank/UTR reference is required.", "reference_required", 400)
    p = _lock(payout_id)
    if p.status == "paid" and p.payment_reference == reference:
        return p                                                       # idempotent retry
    if p.status != "approved":
        raise Conflict(f"Only an approved payout can be marked paid (this one is {p.status}).", "invalid_transition")
    if Payout.objects.filter(payment_reference=reference).exclude(pk=p.pk).exists():
        raise Conflict("That reference was already used for another payout.", "duplicate_reference")
    p.status, p.paid_by, p.paid_at, p.payment_reference = "paid", actor, timezone.now(), reference
    p.save(update_fields=["status", "paid_by", "paid_at", "payment_reference", "updated_at"])
    TeacherEarning.objects.filter(payout=p).update(status="paid", updated_at=timezone.now())
    log_action(actor, "payout.paid", p, reference=reference, net=str(p.net_amount))
    _notify(p, "paid")
    return p


@transaction.atomic
def mark_failed(actor, payout_id, reason: str) -> Payout:
    p = _lock(payout_id)
    if p.status != "approved":
        raise Conflict("Only an approved payout can fail.", "invalid_transition")
    p.status, p.reject_reason = "failed", (reason or "Bank transfer failed")[:300]
    p.save(update_fields=["status", "reject_reason", "updated_at"])
    _release_earnings(p)
    log_action(actor, "payout.failed", p, reason=p.reject_reason)
    _notify(p, "failed")
    return p


def ledger_check() -> list[dict]:
    """Consistency report used by the admin finance screen: every earning must satisfy sale = fee + teacher share, every open payout must equal its
    locked earnings less netted clawbacks, and a paid payout's earnings must all be paid."""
    issues = []
    for e in TeacherEarning.objects.exclude(platform_fee=F("sale_amount") - F("teacher_amount")).values("id", "sale_amount", "platform_fee", "teacher_amount"):
        issues.append({"type": "earning_split_mismatch", **{k: str(v) for k, v in e.items()}})
    for p in Payout.objects.filter(status__in=("requested", "approved", "paid")):
        # reversals recorded after locking are netted into a later payout, so compare against the frozen statement amounts
        frozen = sum((Decimal(v) for v in p.statement.get("by_course", {}).values()), ZERO) - q2(Decimal(p.statement.get("clawback_netted", "0")))
        if q2(frozen) != p.gross_amount:
            issues.append({"type": "payout_gross_mismatch", "payout": p.pk, "gross": str(p.gross_amount), "statement": str(q2(frozen))})
        if p.gross_amount - p.tds_amount != p.net_amount:
            issues.append({"type": "payout_net_mismatch", "payout": p.pk})
        wrong = TeacherEarning.objects.filter(payout=p).exclude(status="paid" if p.status == "paid" else "locked").count()
        if wrong:
            issues.append({"type": "payout_earning_status", "payout": p.pk, "count": wrong})
    return issues
