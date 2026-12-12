from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel
from apps.common.uploads import private_storage

User = settings.AUTH_USER_MODEL
Money = dict(max_digits=12, decimal_places=2)


class Cart(TimeStampedModel):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="cart")
    coupon_code = models.CharField(max_length=40, blank=True)
    referral_code = models.CharField(max_length=20, blank=True)
    use_credit = models.BooleanField(default=False)


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    bundle = models.ForeignKey("catalog.Bundle", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    gift_to_email = models.EmailField(blank=True)  # gifting: enrol an existing user instead of the buyer
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(Q(course__isnull=False) & Q(bundle__isnull=True)) | (Q(course__isnull=True) & Q(bundle__isnull=False)), name="cartitem_course_xor_bundle"),
            models.UniqueConstraint(fields=["cart", "course"], condition=Q(course__isnull=False), name="uniq_cart_course"),
            models.UniqueConstraint(fields=["cart", "bundle"], condition=Q(bundle__isnull=False), name="uniq_cart_bundle"),
        ]


class Coupon(TimeStampedModel):
    class Kind(models.TextChoices):
        COUPON = "coupon"      # entered by the customer
        OFFER = "offer"        # applied automatically
        FLASH = "flash"        # time-boxed automatic sale

    class DiscountType(models.TextChoices):
        PERCENT = "percent"
        FLAT = "flat"

    code = models.CharField(max_length=40, unique=True)
    description = models.CharField(max_length=255, blank=True)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.COUPON)
    discount_type = models.CharField(max_length=8, choices=DiscountType.choices)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    max_discount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_to = models.DateTimeField(null=True, blank=True)
    usage_limit = models.PositiveIntegerField(null=True, blank=True)
    per_user_limit = models.PositiveIntegerField(default=1)
    used_count = models.PositiveIntegerField(default=0)  # incremented under row lock at payment time
    first_purchase_only = models.BooleanField(default=False)
    courses = models.ManyToManyField("catalog.Course", blank=True, related_name="coupons")  # empty = all courses
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(value__gt=0), name="coupon_value_gt_0"),
            models.CheckConstraint(condition=Q(discount_type="flat") | Q(value__lte=100), name="coupon_percent_le_100"),
        ]

    def save(self, *a, **kw):
        self.code = self.code.strip().upper()
        super().save(*a, **kw)


class CouponUsage(models.Model):
    coupon = models.ForeignKey(Coupon, on_delete=models.PROTECT, related_name="usages")
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    order = models.ForeignKey("Order", on_delete=models.PROTECT, related_name="coupon_usages")
    amount = models.DecimalField(**Money)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["coupon", "order"], name="one_coupon_usage_per_order")]  # duplicate webhooks cannot double count


class ReferralCode(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="referral_code")
    code = models.CharField(max_length=20, unique=True)


class Referral(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending"
        REWARDED = "rewarded"
        VOID = "void"

    referrer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="referrals_made")
    referee = models.OneToOneField(User, on_delete=models.CASCADE, related_name="referred_by")
    code = models.CharField(max_length=20)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    rewarded_order = models.ForeignKey("Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(referrer=models.F("referee")), name="no_self_referral")]


class CreditLedger(models.Model):
    """Wallet credits (referral rewards etc.). Balance = SUM(amount). Idempotent via unique key."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="credit_entries")
    amount = models.DecimalField(**Money)  # +credit / -debit
    reason = models.CharField(max_length=100)
    key = models.CharField(max_length=120, unique=True)
    order = models.ForeignKey("Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)


class Order(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending"
        PAID = "paid"
        FAILED = "failed"
        CANCELLED = "cancelled"
        REFUNDED = "refunded"
        PARTIALLY_REFUNDED = "partially_refunded"

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="orders")
    number = models.CharField(max_length=30, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    subtotal = models.DecimalField(**Money)
    discount_total = models.DecimalField(default=Decimal("0"), **Money)
    credit_applied = models.DecimalField(default=Decimal("0"), **Money)
    tax_total = models.DecimalField(default=Decimal("0"), **Money)
    total = models.DecimalField(**Money)
    currency = models.CharField(max_length=3, default="INR")
    coupon = models.ForeignKey(Coupon, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    coupon_code = models.CharField(max_length=40, blank=True)
    referral_code = models.CharField(max_length=20, blank=True)
    billing = models.JSONField(default=dict)         # name, address, state, country, gstin
    tax_breakup = models.JSONField(default=dict)
    cart_hash = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    fulfilled_at = models.DateTimeField(null=True, blank=True)  # enrollments + ledger + invoice created
    refunded_total = models.DecimalField(default=Decimal("0"), **Money)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(total__gte=0) & Q(subtotal__gte=0) & Q(discount_total__gte=0) & Q(tax_total__gte=0), name="order_amounts_non_negative"),
            models.UniqueConstraint(fields=["user", "cart_hash"], condition=Q(status="pending") & ~Q(cart_hash=""), name="one_pending_order_per_cart"),
            models.CheckConstraint(condition=Q(refunded_total__lte=models.F("total")), name="order_refund_not_above_total"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"]), models.Index(fields=["status", "-created_at"])]


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    course = models.ForeignKey("catalog.Course", on_delete=models.PROTECT, related_name="order_items")
    bundle = models.ForeignKey("catalog.Bundle", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    title = models.CharField(max_length=200)           # snapshot
    teacher = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")  # snapshot of owner at sale time
    list_price = models.DecimalField(**Money)
    unit_price = models.DecimalField(**Money)          # price charged before discount (after sale/regional)
    discount = models.DecimalField(default=Decimal("0"), **Money)
    credit = models.DecimalField(default=Decimal("0"), **Money)
    tax = models.DecimalField(default=Decimal("0"), **Money)
    total = models.DecimalField(**Money)
    recipient = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="gifted_items")  # gift
    refunded_amount = models.DecimalField(default=Decimal("0"), **Money)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(total__gte=0) & Q(refunded_amount__lte=models.F("total")), name="orderitem_amounts_valid")]


class Payment(TimeStampedModel):
    class Status(models.TextChoices):
        CREATED = "created"
        AUTHORIZED = "authorized"
        CAPTURED = "captured"
        FAILED = "failed"
        REFUNDED = "refunded"
        PARTIALLY_REFUNDED = "partially_refunded"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    razorpay_order_id = models.CharField(max_length=40, unique=True)
    razorpay_payment_id = models.CharField(max_length=40, unique=True, null=True, blank=True)
    razorpay_signature = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED, db_index=True)
    amount_paise = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, default="INR")
    method = models.CharField(max_length=20, blank=True)
    captured_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    refunded_paise = models.PositiveBigIntegerField(default=0)
    error_code = models.CharField(max_length=60, blank=True)
    error_description = models.CharField(max_length=300, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)  # redacted gateway payload

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(refunded_paise__lte=models.F("amount_paise")), name="payment_refund_not_above_amount")]
        indexes = [models.Index(fields=["status", "-created_at"])]


class PaymentAttempt(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="attempts")
    razorpay_payment_id = models.CharField(max_length=40, null=True, blank=True)
    status = models.CharField(max_length=20)
    method = models.CharField(max_length=20, blank=True)
    error_code = models.CharField(max_length=60, blank=True)
    error_description = models.CharField(max_length=300, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["payment", "razorpay_payment_id", "status"], name="uniq_attempt_event")]


class WebhookEvent(TimeStampedModel):
    class Status(models.TextChoices):
        RECEIVED = "received"
        PROCESSED = "processed"
        FAILED = "failed"
        IGNORED = "ignored"

    event_id = models.CharField(max_length=80, unique=True)  # X-Razorpay-Event-Id (idempotency)
    event_type = models.CharField(max_length=60, db_index=True)
    payload = models.JSONField(default=dict)                 # redacted
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECEIVED, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    razorpay_order_id = models.CharField(max_length=40, blank=True, db_index=True)
    razorpay_payment_id = models.CharField(max_length=40, blank=True, db_index=True)


class Refund(TimeStampedModel):
    class Status(models.TextChoices):
        REQUESTED = "requested"
        APPROVED = "approved"        # approved, not yet (successfully) sent to Razorpay
        REJECTED = "rejected"
        PROCESSING = "processing"    # accepted by Razorpay, awaiting refund.processed
        PROCESSED = "processed"
        FAILED = "failed"
        CANCELLED = "cancelled"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="refunds")
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    order_item = models.ForeignKey(OrderItem, null=True, blank=True, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(**Money)
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED, db_index=True)
    requested_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reject_reason = models.CharField(max_length=500, blank=True)
    razorpay_refund_id = models.CharField(max_length=40, unique=True, null=True, blank=True)
    failure_reason = models.CharField(max_length=300, blank=True)
    revoke_access = models.BooleanField(default=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    finalised = models.BooleanField(default=False)  # ledger/enrollment/earning side effects applied exactly once

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="refund_amount_gt_0"),
                       models.UniqueConstraint(fields=["order_item"], condition=Q(status__in=["requested", "approved", "processing"]), name="one_open_refund_per_item")]


class RefundAttempt(models.Model):
    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="attempts")
    ok = models.BooleanField()
    response = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class InvoiceSequence(models.Model):
    scope = models.CharField(max_length=20, unique=True)  # e.g. "INV-2026"
    last_number = models.PositiveIntegerField(default=0)


class Invoice(TimeStampedModel):
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="invoice")
    number = models.CharField(max_length=30, unique=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    billing = models.JSONField(default=dict)
    lines = models.JSONField(default=list)
    tax_breakup = models.JSONField(default=dict)
    subtotal = models.DecimalField(**Money)
    discount_total = models.DecimalField(**Money)
    tax_total = models.DecimalField(**Money)
    total = models.DecimalField(**Money)
    pdf_file = models.FileField(upload_to="invoices/", blank=True, storage=private_storage)
    pdf_error = models.CharField(max_length=300, blank=True)


class LedgerEntry(models.Model):
    """Append-only financial ledger. Corrections are new entries, never edits."""

    class Type(models.TextChoices):
        PAYMENT = "payment"
        REFUND = "refund"
        TAX_COLLECTED = "tax_collected"
        TAX_REVERSED = "tax_reversed"
        CORRECTION = "correction"

    entry_type = models.CharField(max_length=14, choices=Type.choices, db_index=True)
    amount = models.DecimalField(**Money)  # signed
    currency = models.CharField(max_length=3, default="INR")
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="ledger")
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    refund = models.ForeignKey(Refund, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    key = models.CharField(max_length=120, unique=True)   # idempotency
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def save(self, *a, **kw):
        if self.pk:
            raise PermissionError("Ledger entries are immutable; add a correction entry instead.")
        super().save(*a, **kw)

    def delete(self, *a, **kw):
        raise PermissionError("Ledger entries cannot be deleted.")


class ReconciliationLog(models.Model):
    kind = models.CharField(max_length=10)  # payment | refund
    reference = models.CharField(max_length=60, db_index=True)
    outcome = models.CharField(max_length=30)  # ok | fixed | mismatch | error
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
"""placeholder replaced when the commerce app is built"""
