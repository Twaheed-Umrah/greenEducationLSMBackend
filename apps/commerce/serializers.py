from rest_framework import serializers

from .models import Coupon, Invoice, LedgerEntry, Order, OrderItem, Payment, ReconciliationLog, Refund, WebhookEvent


class CartItemInput(serializers.Serializer):
    course_id = serializers.IntegerField(required=False)
    bundle_id = serializers.IntegerField(required=False)
    gift_to_email = serializers.EmailField(required=False, allow_blank=True)

    def validate(self, a):
        if bool(a.get("course_id")) == bool(a.get("bundle_id")):
            raise serializers.ValidationError("Provide exactly one of course_id or bundle_id.")
        return a


class BillingSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    address = serializers.CharField(max_length=300, required=False, allow_blank=True)
    city = serializers.CharField(max_length=100, required=False, allow_blank=True)
    state = serializers.CharField(max_length=100, required=False, allow_blank=True)
    pincode = serializers.CharField(max_length=12, required=False, allow_blank=True)
    country = serializers.CharField(max_length=2, required=False, allow_blank=True)
    gstin = serializers.CharField(max_length=15, required=False, allow_blank=True)


class CheckoutSerializer(serializers.Serializer):
    items = CartItemInput(many=True, required=False)  # omitted -> use the saved cart
    coupon_code = serializers.CharField(max_length=40, required=False, allow_blank=True)
    referral_code = serializers.CharField(max_length=20, required=False, allow_blank=True)
    use_credit = serializers.BooleanField(required=False)
    billing = BillingSerializer(required=False)


class VerifySerializer(serializers.Serializer):
    order_id = serializers.IntegerField()
    razorpay_order_id = serializers.CharField(max_length=40)
    razorpay_payment_id = serializers.CharField(max_length=40)
    razorpay_signature = serializers.CharField(max_length=128)


class OrderItemSerializer(serializers.ModelSerializer):
    refundable = serializers.SerializerMethodField()
    course_slug = serializers.CharField(source="course.slug", read_only=True)

    class Meta:
        model = OrderItem
        fields = ("id", "course", "course_slug", "title", "unit_price", "discount", "credit", "tax", "total", "refunded_amount", "refundable")

    def get_refundable(self, o) -> str:
        from .refunds import refundable

        return str(max(refundable(o), 0))


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    invoice_number = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ("id", "number", "status", "subtotal", "discount_total", "credit_applied", "tax_total", "total", "currency", "coupon_code", "tax_breakup", "created_at",
                  "paid_at", "refunded_total", "items", "invoice_number")

    def get_invoice_number(self, o) -> str | None:
        inv = Invoice.objects.filter(order=o).first()
        return inv.number if inv else None


class RefundSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.number", read_only=True)

    class Meta:
        model = Refund
        fields = ("id", "order", "order_number", "order_item", "amount", "reason", "status", "reject_reason", "failure_reason", "created_at", "processed_at")


class RefundRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


# ---- admin
class AdminPaymentSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.number", read_only=True)

    class Meta:
        model = Payment
        fields = ("id", "order", "order_number", "razorpay_order_id", "razorpay_payment_id", "status", "amount_paise", "currency", "method", "captured_at", "refunded_paise",
                  "error_code", "error_description", "created_at")


class AdminOrderSerializer(OrderSerializer):
    user_email = serializers.CharField(source="user.email", read_only=True)
    payments = AdminPaymentSerializer(many=True, read_only=True)

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + ("user", "user_email", "payments", "billing", "fulfilled_at")


class AdminRefundSerializer(RefundSerializer):
    requested_by_email = serializers.CharField(source="requested_by.email", read_only=True, default=None)

    class Meta(RefundSerializer.Meta):
        fields = RefundSerializer.Meta.fields + ("requested_by_email", "razorpay_refund_id", "revoke_access", "reviewed_at")


class AdminRefundCreate(serializers.Serializer):
    order_item = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=__import__('decimal').Decimal('0.01'))
    reason = serializers.CharField(max_length=500)
    revoke_access = serializers.BooleanField(default=True)


class RejectSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


class CouponSerializer(serializers.ModelSerializer):
    course_ids = serializers.PrimaryKeyRelatedField(source="courses", many=True, queryset=__import__("apps.catalog.models", fromlist=["Course"]).Course.objects.all(), required=False)

    class Meta:
        model = Coupon
        fields = ("id", "code", "description", "kind", "discount_type", "value", "max_discount", "min_order_amount", "valid_from", "valid_to", "usage_limit", "per_user_limit",
                  "used_count", "first_purchase_only", "course_ids", "is_active")
        read_only_fields = ("used_count",)

    def validate(self, a):
        if a.get("discount_type") == "percent" and a.get("value") and a["value"] > 100:
            raise serializers.ValidationError({"value": "Percent discounts cannot exceed 100."})
        if a.get("value") is not None and a["value"] <= 0:
            raise serializers.ValidationError({"value": "Must be greater than zero."})
        vf, vt = a.get("valid_from"), a.get("valid_to")
        if vf and vt and vt <= vf:
            raise serializers.ValidationError({"valid_to": "Must be after valid_from."})
        return a


class LedgerSerializer(serializers.ModelSerializer):
    class Meta:
        model = LedgerEntry
        fields = ("id", "entry_type", "amount", "currency", "order", "payment", "refund", "description", "created_at")


class WebhookEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = WebhookEvent
        fields = ("id", "event_id", "event_type", "status", "attempts", "last_error", "razorpay_order_id", "razorpay_payment_id", "created_at", "processed_at")


class ReconciliationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReconciliationLog
        fields = ("id", "kind", "reference", "outcome", "detail", "created_at")
