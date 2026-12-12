from django.urls import path

from . import views as v

urlpatterns = [
    path("cart/", v.CartView.as_view()),
    path("cart/items/<int:pk>/", v.CartItemDeleteView.as_view()),
    path("cart/promo/", v.CartPromoView.as_view()),
    path("checkout/quote/", v.CheckoutQuoteView.as_view()),
    path("checkout/orders/", v.CreateOrderView.as_view()),
    path("checkout/verify/", v.VerifyPaymentView.as_view()),
    path("checkout/orders/<int:pk>/cancel/", v.CancelOrderView.as_view()),
    path("webhooks/razorpay/", v.RazorpayWebhookView.as_view()),
    path("orders/", v.MyOrdersView.as_view()),
    path("orders/<int:pk>/", v.MyOrderDetailView.as_view()),
    path("orders/<int:pk>/invoice/", v.InvoiceLinkView.as_view()),
    path("orders/items/<int:item_id>/refund/", v.RequestRefundView.as_view()),
    path("refunds/", v.MyRefundsView.as_view()),
    path("me/wallet/", v.MyWalletView.as_view()),
    path("admin/orders/", v.AdminOrderListView.as_view()),
    path("admin/orders/<int:pk>/", v.AdminOrderDetailView.as_view()),
    path("admin/payments/", v.AdminPaymentListView.as_view()),
    path("admin/refunds/", v.AdminRefundListView.as_view()),
    path("admin/refunds/create/", v.AdminRefundCreateView.as_view()),
    path("admin/refunds/<int:pk>/approve/", v.AdminRefundApproveView.as_view()),
    path("admin/refunds/<int:pk>/reject/", v.AdminRefundRejectView.as_view()),
    path("admin/coupons/", v.AdminCouponListCreateView.as_view()),
    path("admin/coupons/<int:pk>/", v.AdminCouponDetailView.as_view()),
    path("admin/ledger/", v.AdminLedgerListView.as_view()),
    path("admin/webhook-events/", v.AdminWebhookEventListView.as_view()),
    path("admin/webhook-events/<int:pk>/retry/", v.AdminWebhookRetryView.as_view()),
    path("admin/reconciliation/", v.AdminReconciliationListView.as_view()),
    path("admin/reconciliation/run/", v.AdminReconcileNowView.as_view()),
]
