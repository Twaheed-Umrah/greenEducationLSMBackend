from django.contrib import admin

from apps.common.admin import auto_register

from .models import (
    Cart,
    CartItem,
    Coupon,
    CouponUsage,
    CreditLedger,
    Invoice,
    InvoiceSequence,
    LedgerEntry,
    Order,
    OrderItem,
    Payment,
    PaymentAttempt,
    ReconciliationLog,
    Referral,
    ReferralCode,
    Refund,
    RefundAttempt,
    WebhookEvent,
)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "number", "user", "status", "total", "currency", "paid_at", "created_at")
    list_filter = ("status", "currency")
    search_fields = ("number", "user__email", "payments__razorpay_order_id")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "razorpay_payment_id", "amount_paise", "status", "method", "created_at")
    list_filter = ("status", "method")
    search_fields = ("razorpay_payment_id", "order__number")


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "requested_by", "amount", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("order__number", "requested_by__email", "razorpay_refund_id")


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("id", "number", "order", "total", "issued_at")
    search_fields = ("number", "order__number")


auto_register(
    Cart,
    CartItem,
    Coupon,
    CouponUsage,
    ReferralCode,
    Referral,
    CreditLedger,
    OrderItem,
    PaymentAttempt,
    WebhookEvent,
    RefundAttempt,
    InvoiceSequence,
    LedgerEntry,
    ReconciliationLog,
)
