"""Server-side pricing. The client never supplies a price: everything here is recomputed from the database.
Money is Decimal rounded half-up to 2 places; allocations put the rounding remainder on the last line so parts always sum to the whole.

Policy (documented assumptions):
* One promotion per order: the best of {automatic offer, entered coupon, referral welcome discount} - discounts are not stacked.
* Prices are tax-exclusive unless TAX_INCLUSIVE_PRICING is on. GST applies to the discounted price; wallet credit is a payment instrument
  (reduces what is charged) and does not reduce the taxable value.
* Bundle prices are split across the bundle's courses in proportion to their current prices.
"""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from apps.catalog import services as catalog
from apps.catalog.models import Bundle, Course
from apps.common.exceptions import ServiceError
from apps.enrollments import services as enrollments
from apps.site_config.services import gst_rate

from .models import Coupon, CouponUsage, CreditLedger, Order, ReferralCode

ZERO = Decimal("0")


def q2(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def to_paise(x: Decimal) -> int:
    return int((q2(x) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split `total` across weights proportionally; remainder goes to the last non-zero weight."""
    total = q2(total)
    s = sum(weights)
    if total == 0 or s == 0:
        return [ZERO for _ in weights]
    out, running = [], ZERO
    last = max(i for i, w in enumerate(weights) if w > 0)
    for i, w in enumerate(weights):
        part = total - running if i == last else q2(total * w / s)
        part = part if w > 0 else ZERO
        out.append(part)
        running += part
    return out


@dataclass
class Line:
    course: Course
    bundle: Bundle | None
    recipient: object
    list_price: Decimal
    unit_price: Decimal
    discount: Decimal = ZERO
    tax: Decimal = ZERO
    credit: Decimal = ZERO
    total: Decimal = ZERO  # amount due for the line after discount and tax, before credit


@dataclass
class Quote:
    lines: list[Line]
    subtotal: Decimal = ZERO
    discount_total: Decimal = ZERO
    tax_total: Decimal = ZERO
    credit_applied: Decimal = ZERO
    total: Decimal = ZERO        # to be paid at the gateway
    coupon: Coupon | None = None
    coupon_code: str = ""
    referral_code: str = ""
    promo: dict = field(default_factory=dict)
    tax_breakup: dict = field(default_factory=dict)
    currency: str = "INR"

    def as_dict(self):
        return {"currency": self.currency, "subtotal": str(self.subtotal), "discount_total": str(self.discount_total), "tax_total": str(self.tax_total),
                "credit_applied": str(self.credit_applied), "total": str(self.total), "promo": self.promo, "tax_breakup": self.tax_breakup,
                "items": [{"course_id": l.course.pk, "title": l.course.title, "bundle_id": l.bundle.pk if l.bundle else None, "list_price": str(l.list_price),
                           "unit_price": str(l.unit_price), "discount": str(l.discount), "tax": str(l.tax), "total": str(l.total), "credit": str(l.credit)} for l in self.lines]}


# ----------------------------------------------------------------------------- building lines
def _resolve_recipient(buyer, email):
    if not email:
        return buyer
    from apps.accounts.models import User

    u = User.objects.filter(email__iexact=email.strip(), status="active", role="student").first()
    if not u:
        raise ServiceError("Gift recipient must have an active student account.", "invalid_gift_recipient")
    return u


def build_lines(buyer, items, country="") -> list[Line]:
    lines, seen = [], set()
    for it in items:
        recipient = _resolve_recipient(buyer, it.get("gift_to_email", ""))
        if it.get("course"):
            c = it["course"]
            if c.status != "published" or c.deleted_at:
                raise ServiceError(f"'{c.title}' is not available.", "course_unavailable", 409)
            price = q2(catalog.unit_price(c, country))
            new = [Line(c, None, recipient, q2(c.price), price)]
        else:
            b = it["bundle"]
            if not b.is_active:
                raise ServiceError(f"Bundle '{b.title}' is not available.", "bundle_unavailable", 409)
            courses = [bc.course for bc in b.bundlecourse_set.select_related("course").order_by("position")]
            if any(c.status != "published" or c.deleted_at for c in courses):
                raise ServiceError(f"Bundle '{b.title}' contains an unavailable course.", "bundle_unavailable", 409)
            prices = [q2(catalog.unit_price(c, country)) for c in courses]
            shares = allocate(b.price, prices if sum(prices) > 0 else [Decimal(1)] * len(courses))
            new = [Line(c, b, recipient, q2(c.price), sh) for c, sh in zip(courses, shares)]
        for l in new:
            key = (l.course.pk, l.recipient.pk)
            if key in seen:
                raise ServiceError(f"'{l.course.title}' appears more than once in this order.", "duplicate_item")
            seen.add(key)
            if enrollments.has_access(l.recipient, l.course):
                who = "You are" if l.recipient.pk == buyer.pk else "The recipient is"
                raise ServiceError(f"{who} already enrolled in '{l.course.title}'.", "already_enrolled", 409)
        lines.extend(new)
    if not lines:
        raise ServiceError("Your cart is empty.", "empty_cart")
    return lines


# ----------------------------------------------------------------------------- promotions
def _in_window(c: Coupon, now):
    return (not c.valid_from or c.valid_from <= now) and (not c.valid_to or c.valid_to >= now)


def coupon_problem(c: Coupon, user, lines: list[Line], now=None) -> str | None:
    """Returns a customer-safe reason when the coupon cannot be used, else None."""
    now = now or timezone.now()
    if not c.is_active:
        return "This coupon is not active."
    if not _in_window(c, now):
        return "This coupon is expired or not yet valid."
    if c.usage_limit is not None and c.used_count >= c.usage_limit:
        return "This coupon has reached its usage limit."
    if c.per_user_limit and CouponUsage.objects.filter(coupon=c, user=user).count() >= c.per_user_limit:
        return "You have already used this coupon."
    if c.first_purchase_only and Order.objects.filter(user=user, status__in=["paid", "partially_refunded", "refunded"]).exists():
        return "This coupon is only valid on a first purchase."
    elig = _eligible(c, lines)
    if not elig:
        return "This coupon does not apply to the items in your cart."
    if sum(l.unit_price for l in elig) < c.min_order_amount:
        return f"A minimum order of {c.min_order_amount} is required for this coupon."
    return None


def _eligible(c: Coupon, lines):
    ids = set(c.courses.values_list("pk", flat=True))
    return [l for l in lines if (not ids or l.course.pk in ids) and l.unit_price > 0]


def coupon_amount(c: Coupon, lines) -> Decimal:
    elig = _eligible(c, lines)
    base = sum(l.unit_price for l in elig)
    amt = q2(base * c.value / 100) if c.discount_type == "percent" else min(q2(c.value), base)
    if c.max_discount is not None:
        amt = min(amt, q2(c.max_discount))
    return min(amt, base)


def _referral(user, code):
    if not code:
        return None
    rc = ReferralCode.objects.filter(code=code.strip().upper()).select_related("user").first()
    if not rc or rc.user_id == user.pk:
        raise ServiceError("This referral code is not valid.", "invalid_referral")
    if Order.objects.filter(user=user, status__in=["paid", "partially_refunded", "refunded"]).exists():
        raise ServiceError("Referral codes are only valid on your first purchase.", "referral_not_eligible")
    from .models import Referral

    ex = Referral.objects.filter(referee=user).first()
    if ex and ex.code != rc.code:
        raise ServiceError("A different referral code is already linked to your account.", "referral_not_eligible")
    return rc


def pick_promotion(user, lines, coupon_code="", referral_code=""):
    now = timezone.now()
    cands = []  # (amount, kind, coupon, label)
    for c in Coupon.objects.filter(kind__in=["offer", "flash"], is_active=True):
        if coupon_problem(c, user, lines, now) is None:
            amt = coupon_amount(c, lines)
            if amt > 0:
                cands.append((amt, c.kind, c, c.description or c.code))
    if coupon_code:
        c = Coupon.objects.filter(code=coupon_code.strip().upper(), kind="coupon").first()
        if not c:
            raise ServiceError("This coupon code is not valid.", "invalid_coupon")
        problem = coupon_problem(c, user, lines, now)
        if problem:
            raise ServiceError(problem, "coupon_not_applicable")
        cands.append((coupon_amount(c, lines), "coupon", c, c.code))
    ref = _referral(user, referral_code)
    if ref:
        pct = Decimal(str(settings.REFERRAL_REFEREE_DISCOUNT_PERCENT))
        base = sum(l.unit_price for l in lines)
        cands.append((q2(base * pct / 100), "referral", None, f"Referral welcome {pct}%"))
    if not cands:
        return None
    best = max(cands, key=lambda x: x[0])
    return best if best[0] > 0 else None


# ----------------------------------------------------------------------------- quote
def credit_balance(user) -> Decimal:
    return q2(CreditLedger.objects.filter(user=user).aggregate(s=Sum("amount"))["s"] or ZERO)


def quote(user, items, *, coupon_code="", referral_code="", use_credit=False, billing=None, country="") -> Quote:
    billing = billing or {}
    lines = build_lines(user, items, country or billing.get("country", ""))
    q = Quote(lines=lines, currency=settings.RAZORPAY_CURRENCY, referral_code="")
    q.subtotal = q2(sum(l.unit_price for l in lines))
    promo = pick_promotion(user, lines, coupon_code, referral_code)
    if promo:
        amount, kind, coupon, label = promo
        elig_ids = {id(l) for l in _eligible(coupon, lines)} if coupon else None
        weights = [l.unit_price if (elig_ids is None or id(l) in elig_ids) else ZERO for l in lines]
        for l, part in zip(lines, allocate(amount, weights)):
            l.discount = min(part, l.unit_price)
        q.coupon, q.coupon_code = coupon, (coupon.code if coupon and kind == "coupon" else "")
        q.referral_code = referral_code.strip().upper() if kind == "referral" else ""
        q.promo = {"kind": kind, "label": label, "amount": str(amount)}
    q.discount_total = q2(sum(l.discount for l in lines))
    rate = gst_rate()
    inclusive = settings.TAX_INCLUSIVE_PRICING
    for l in lines:
        taxable = l.unit_price - l.discount
        if rate > 0 and taxable > 0:
            l.tax = q2(taxable - taxable / (1 + rate / 100)) if inclusive else q2(taxable * rate / 100)
        l.total = taxable if inclusive else taxable + l.tax
    q.tax_total = q2(sum(l.tax for l in lines))
    company_state = (getattr(settings, "COMPANY_STATE", "") or "").strip().lower()
    buyer_state = (billing.get("state") or "").strip().lower()
    intra = bool(company_state and buyer_state and company_state == buyer_state)
    if q.tax_total > 0:
        half = q2(q.tax_total / 2)
        q.tax_breakup = {"rate": str(rate), "inclusive": inclusive, **({"cgst": str(half), "sgst": str(q.tax_total - half)} if intra else {"igst": str(q.tax_total)})}
    order_total = q2(sum(l.total for l in lines))
    if use_credit:
        applied = min(credit_balance(user), order_total)
        q.credit_applied = q2(applied)
        for l, part in zip(lines, allocate(q.credit_applied, [l.total for l in lines])):
            l.credit = part
    q.total = q2(order_total - q.credit_applied)
    return q
