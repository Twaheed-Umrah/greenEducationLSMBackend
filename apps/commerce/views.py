from django.conf import settings
from django.db import transaction
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Bundle, Course
from apps.common.audit import log_action
from apps.common.exceptions import NotFound, ServiceError
from apps.common.permissions import IsStudent, require
from apps.common.throttling import throttled
from apps.common.uploads import signed_media_url

from . import pricing, refunds, services, webhooks
from .models import Cart, CartItem, Coupon, CreditLedger, Invoice, LedgerEntry, Order, OrderItem, Payment, ReconciliationLog, Refund, ReferralCode, WebhookEvent
from .serializers import (AdminOrderSerializer, AdminPaymentSerializer, AdminRefundCreate, AdminRefundSerializer, CartItemInput, CheckoutSerializer, CouponSerializer,
                          LedgerSerializer, OrderSerializer, ReconciliationSerializer, RefundRequestSerializer, RefundSerializer, RejectSerializer, VerifySerializer,
                          WebhookEventSerializer)


def _cart(user) -> Cart:
    return Cart.objects.get_or_create(user=user)[0]


def _items_from_cart(cart):
    out = []
    for ci in cart.items.select_related("course__teacher", "bundle"):
        d = {"gift_to_email": ci.gift_to_email}
        d["course" if ci.course_id else "bundle"] = ci.course or ci.bundle
        out.append(d)
    return out


def _items_from_payload(items):
    out = []
    for it in items:
        d = {"gift_to_email": it.get("gift_to_email", "")}
        if it.get("course_id"):
            c = Course.objects.filter(pk=it["course_id"], deleted_at__isnull=True).first()
            if not c:
                raise NotFound("Course not found.")
            d["course"] = c
        else:
            b = Bundle.objects.filter(pk=it["bundle_id"]).first()
            if not b:
                raise NotFound("Bundle not found.")
            d["bundle"] = b
        out.append(d)
    return out


def _country(request):
    return (request.query_params.get("country") or "").upper()[:2]


# ------------------------------------------------------------------ cart
@extend_schema(tags=["cart"], responses=OpenApiTypes.OBJECT)
class CartView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    @staticmethod
    def _cart_items(cart):
        return [
            {
                "id": item.pk,
                "course_id": item.course_id,
                "bundle_id": item.bundle_id,
                "title": item.course.title if item.course_id else item.bundle.title,
                "gift_to_email": item.gift_to_email,
            }
            for item in cart.items.select_related("course", "bundle")
        ]

    def get(self, request):
        cart = _cart(request.user)
        if not cart.items.exists():
            return Response({"items": [], "cart_items": [], "total": "0.00", "subtotal": "0.00",
                             "coupon_code": cart.coupon_code, "referral_code": cart.referral_code,
                             "credit_balance": str(pricing.credit_balance(request.user)), "use_credit": cart.use_credit})
        try:
            q = pricing.quote(request.user, _items_from_cart(cart), coupon_code=cart.coupon_code, referral_code=cart.referral_code, use_credit=cart.use_credit, country=_country(request))
        except ServiceError as e:
            if e.code in ("invalid_coupon", "coupon_not_applicable", "invalid_referral", "referral_not_eligible"):
                cart.coupon_code, cart.referral_code = "", ""
                cart.save(update_fields=["coupon_code", "referral_code", "updated_at"])
                q = pricing.quote(request.user, _items_from_cart(cart), use_credit=cart.use_credit, country=_country(request))
                return Response({**q.as_dict(), "cart_items": self._cart_items(cart), "referral_code": cart.referral_code,
                                 "credit_balance": str(pricing.credit_balance(request.user)), "use_credit": cart.use_credit, "warning": e.message})
            raise
        return Response({**q.as_dict(), "cart_items": self._cart_items(cart), "coupon_code": cart.coupon_code,
                         "referral_code": cart.referral_code, "credit_balance": str(pricing.credit_balance(request.user)),
                         "use_credit": cart.use_credit})

    @extend_schema(request=CartItemInput)
    def post(self, request):
        ser = CartItemInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        cart = _cart(request.user)
        if d.get("course_id"):
            c = Course.objects.filter(pk=d["course_id"], status="published", deleted_at__isnull=True).first()
            if not c:
                raise NotFound("Course not found.")
            if c.teacher_id == request.user.pk:
                raise ServiceError("You cannot buy your own course.", "own_course", 409)
            CartItem.objects.get_or_create(cart=cart, course=c, defaults={"gift_to_email": d.get("gift_to_email", "")})
        else:
            b = Bundle.objects.filter(pk=d["bundle_id"], is_active=True).first()
            if not b:
                raise NotFound("Bundle not found.")
            CartItem.objects.get_or_create(cart=cart, bundle=b, defaults={"gift_to_email": d.get("gift_to_email", "")})
        return Response(status=status.HTTP_201_CREATED, data={"detail": "Added to cart."})


@extend_schema(tags=["cart"], request=None, responses={204: None})
class CartItemDeleteView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def delete(self, request, pk):
        CartItem.objects.filter(pk=pk, cart__user=request.user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["cart"], responses=OpenApiTypes.OBJECT)
@throttled("coupon")
class CartPromoView(APIView):
    """POST {coupon_code?, referral_code?, use_credit?} validates against the real cart and stores it; invalid codes are rejected with a reason."""

    permission_classes = [IsAuthenticated, IsStudent]

    @extend_schema(request=CheckoutSerializer)
    def post(self, request):
        cart = _cart(request.user)
        coupon = (request.data.get("coupon_code") or "").strip()
        referral = (request.data.get("referral_code") or "").strip()
        use_credit = bool(request.data.get("use_credit", cart.use_credit))
        q = pricing.quote(request.user, _items_from_cart(cart), coupon_code=coupon, referral_code=referral, use_credit=use_credit, country=_country(request))
        cart.coupon_code, cart.referral_code, cart.use_credit = coupon.upper(), referral.upper(), use_credit
        cart.save()
        return Response(q.as_dict())

    def delete(self, request):
        cart = _cart(request.user)
        cart.coupon_code = cart.referral_code = ""
        cart.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ checkout
def _checkout_args(request, ser):
    d = ser.validated_data
    cart = _cart(request.user)
    items = _items_from_payload(d["items"]) if d.get("items") else _items_from_cart(cart)
    from_cart = not d.get("items")
    return dict(items=items, coupon_code=d.get("coupon_code", cart.coupon_code if from_cart else ""), referral_code=d.get("referral_code", cart.referral_code if from_cart else ""),
                use_credit=d.get("use_credit", cart.use_credit if from_cart else False), billing=d.get("billing") or {}, country=_country(request))


@extend_schema(tags=["checkout"], request=CheckoutSerializer, responses=OpenApiTypes.OBJECT)
class CheckoutQuoteView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request):
        ser = CheckoutSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        a = _checkout_args(request, ser)
        return Response(pricing.quote(request.user, a["items"], coupon_code=a["coupon_code"], referral_code=a["referral_code"], use_credit=a["use_credit"], billing=a["billing"], country=a["country"]).as_dict())


@extend_schema(tags=["checkout"], request=CheckoutSerializer, responses=OpenApiTypes.OBJECT)
@throttled("payment")
class CreateOrderView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request):
        ser = CheckoutSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        order, pay, q = services.start_checkout(request.user, **_checkout_args(request, ser))
        body = {"order_id": order.pk, "order_number": order.number, "status": order.status, "total": str(order.total), "currency": order.currency, "quote": q.as_dict()}
        if pay is not None:
            body.update({"razorpay_order_id": pay.razorpay_order_id, "razorpay_key_id": settings.RAZORPAY_KEY_ID, "amount_paise": pay.amount_paise, "requires_payment": True})
        else:
            body["requires_payment"] = False  # free / fully covered: already enrolled
        return Response(body, status=status.HTTP_201_CREATED)


@extend_schema(tags=["checkout"], request=VerifySerializer, responses=OpenApiTypes.OBJECT)
@throttled("payment")
class VerifyPaymentView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request):
        ser = VerifySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        order, pay = services.verify_payment(request.user, d["order_id"], d["razorpay_order_id"], d["razorpay_payment_id"], d["razorpay_signature"])
        order.refresh_from_db()
        return Response({"status": order.status, "order_id": order.pk, "enrolled": bool(order.fulfilled_at)})


@extend_schema(tags=["checkout"], request=None, responses=OrderSerializer)
class CancelOrderView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request, pk):
        return Response(OrderSerializer(services.cancel_pending_order(request.user, pk)).data)


@method_decorator(csrf_exempt, name="dispatch")
class RazorpayWebhookView(APIView):
    """Server-to-server. No user auth: authenticity comes from the HMAC over the raw body."""

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def post(self, request):
        raw = request.body  # must be read before any parsing
        code, msg = webhooks.receive(raw, request.META.get("HTTP_X_RAZORPAY_SIGNATURE", ""), request.META.get("HTTP_X_RAZORPAY_EVENT_ID", ""))
        return Response({"status": msg}, status=code)


# ------------------------------------------------------------------ orders, invoices, refunds, wallet
@extend_schema(tags=["orders"], responses=OrderSerializer(many=True))
class MyOrdersView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = OrderSerializer
    filterset_fields = ["status"]

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related("items").order_by("-created_at")


@extend_schema(tags=["orders"], responses=OrderSerializer)
class MyOrderDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = OrderSerializer

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related("items")


@extend_schema(tags=["orders"], responses=OpenApiTypes.OBJECT)
class InvoiceLinkView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        inv = Invoice.objects.filter(order_id=pk, order__user=request.user).first()
        if not inv:
            raise NotFound()
        if not inv.pdf_file:
            raise ServiceError("Your invoice is being generated. Please try again in a moment.", "invoice_pending", 202)
        return Response({"number": inv.number, "url": signed_media_url("invoice", inv.pk, request.user.pk)})


@extend_schema(tags=["orders"], request=RefundRequestSerializer, responses=RefundSerializer)
class RequestRefundView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request, item_id):
        ser = RefundRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(RefundSerializer(refunds.request_refund(request.user, item_id, ser.validated_data["reason"])).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["orders"], responses=RefundSerializer(many=True))
class MyRefundsView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = RefundSerializer

    def get_queryset(self):
        return Refund.objects.filter(order__user=self.request.user).select_related("order").order_by("-created_at")


@extend_schema(tags=["student"], responses=OpenApiTypes.OBJECT)
class MyWalletView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rc, _ = ReferralCode.objects.get_or_create(user=request.user, defaults={"code": __import__("secrets").token_hex(4).upper()})
        return Response({"credit_balance": str(pricing.credit_balance(request.user)), "referral_code": rc.code,
                         "referrals": request.user.referrals_made.count(), "rewarded": request.user.referrals_made.filter(status="rewarded").count(),
                         "history": list(CreditLedger.objects.filter(user=request.user).order_by("-id").values("amount", "reason", "created_at")[:50])})


# ------------------------------------------------------------------ admin
@extend_schema(tags=["admin-finance"])
class AdminOrderListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("order.view")]
    serializer_class = AdminOrderSerializer
    filterset_fields = ["status", "user"]
    search_fields = ["number", "user__email", "coupon_code"]
    ordering = ["-created_at"]

    def get_queryset(self):
        return Order.objects.select_related("user").prefetch_related("items", "payments")


@extend_schema(tags=["admin-finance"])
class AdminOrderDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated, require("order.view")]
    serializer_class = AdminOrderSerializer
    queryset = Order.objects.select_related("user").prefetch_related("items", "payments")


@extend_schema(tags=["admin-finance"])
class AdminPaymentListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("payment.view")]
    serializer_class = AdminPaymentSerializer
    filterset_fields = ["status", "method"]
    search_fields = ["razorpay_order_id", "razorpay_payment_id", "order__number"]
    ordering = ["-created_at"]
    queryset = Payment.objects.select_related("order")


@extend_schema(tags=["admin-finance"])
class AdminRefundListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("refund.view")]
    serializer_class = AdminRefundSerializer
    filterset_fields = ["status"]
    search_fields = ["order__number", "razorpay_refund_id"]
    ordering = ["-created_at"]
    queryset = Refund.objects.select_related("order", "requested_by")


@extend_schema(tags=["admin-finance"], request=AdminRefundCreate, responses=AdminRefundSerializer)
class AdminRefundCreateView(APIView):
    permission_classes = [IsAuthenticated, require("payment.refund")]

    def post(self, request):
        ser = AdminRefundCreate(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        r = refunds.admin_initiate(request.user, d["order_item"], d["amount"], d["reason"], revoke_access=d["revoke_access"])
        r.refresh_from_db()
        return Response(AdminRefundSerializer(r).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["admin-finance"], request=None, responses=AdminRefundSerializer)
class AdminRefundApproveView(APIView):
    permission_classes = [IsAuthenticated, require("refund.approve")]

    def post(self, request, pk):
        r = refunds.approve(request.user, pk)
        r.refresh_from_db()
        return Response(AdminRefundSerializer(r).data)


@extend_schema(tags=["admin-finance"], request=RejectSerializer, responses=AdminRefundSerializer)
class AdminRefundRejectView(APIView):
    permission_classes = [IsAuthenticated, require("refund.reject")]

    def post(self, request, pk):
        ser = RejectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(AdminRefundSerializer(refunds.reject(request.user, pk, ser.validated_data["reason"])).data)


@extend_schema(tags=["admin-finance"])
class AdminCouponListCreateView(generics.ListCreateAPIView):
    serializer_class = CouponSerializer
    queryset = Coupon.objects.all().order_by("-created_at")
    search_fields = ["code", "description"]
    filterset_fields = ["kind", "is_active"]

    def get_permissions(self):
        return [IsAuthenticated(), require("coupon.manage" if self.request.method == "POST" else "coupon.view")()]

    def perform_create(self, ser):
        c = ser.save(created_by=self.request.user)
        log_action(self.request.user, "coupon.create", c)


@extend_schema(tags=["admin-finance"])
class AdminCouponDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = CouponSerializer
    queryset = Coupon.objects.all()
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        return [IsAuthenticated(), require("coupon.view" if self.request.method == "GET" else "coupon.manage")()]

    def perform_destroy(self, inst):
        if inst.usages.exists():  # historical usage must stay explainable: deactivate instead of delete
            inst.is_active = False
            inst.save(update_fields=["is_active", "updated_at"])
            log_action(self.request.user, "coupon.deactivate", inst)
        else:
            log_action(self.request.user, "coupon.delete", inst)
            inst.delete()


@extend_schema(tags=["admin-finance"])
class AdminLedgerListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("finance.view_sensitive")]
    serializer_class = LedgerSerializer
    filterset_fields = ["entry_type", "order"]
    ordering = ["-id"]
    queryset = LedgerEntry.objects.all()


@extend_schema(tags=["admin-finance"])
class AdminWebhookEventListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("webhook.view")]
    serializer_class = WebhookEventSerializer
    filterset_fields = ["status", "event_type"]
    search_fields = ["event_id", "razorpay_order_id", "razorpay_payment_id"]
    ordering = ["-id"]
    queryset = WebhookEvent.objects.all()


@extend_schema(tags=["admin-finance"], request=None, responses=WebhookEventSerializer)
class AdminWebhookRetryView(APIView):
    permission_classes = [IsAuthenticated, require("webhook.update")]

    def post(self, request, pk):
        ev = WebhookEvent.objects.filter(pk=pk).first()
        if not ev:
            raise NotFound()
        if ev.status == "failed":
            ev.attempts = 0
            ev.save(update_fields=["attempts", "updated_at"])
        ev = webhooks.process(ev.pk)
        log_action(request.user, "webhook.retry", ev)
        return Response(WebhookEventSerializer(ev).data)


@extend_schema(tags=["admin-finance"])
class AdminReconciliationListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("finance.reconcile")]
    serializer_class = ReconciliationSerializer
    filterset_fields = ["kind", "outcome"]
    ordering = ["-id"]
    queryset = ReconciliationLog.objects.all()


@extend_schema(tags=["admin-finance"], request=None, responses=OpenApiTypes.OBJECT)
class AdminReconcileNowView(APIView):
    permission_classes = [IsAuthenticated, require("finance.reconcile")]

    def post(self, request):
        from .tasks import reconcile_pending_payments, reconcile_refunds

        log_action(request.user, "finance.reconcile_run")
        return Response({"payments": reconcile_pending_payments(), "refunds": reconcile_refunds()})
