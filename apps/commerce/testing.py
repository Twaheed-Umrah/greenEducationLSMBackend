"""In-memory gateway used by the automated tests (settings override RAZORPAY_GATEWAY_CLASS). It mimics Razorpay's
resource shapes. It is never used outside tests; signature verification is inherited from the real implementation."""
import itertools

from .gateway import BaseGateway, GatewayError

_ids = itertools.count(1000)


class FakeGateway(BaseGateway):
    orders: dict = {}
    payments: dict = {}
    refunds: dict = {}
    fail_next: list = []   # exception instances raised by the next gateway call(s)
    calls: list = []

    @classmethod
    def reset(cls):
        cls.orders, cls.payments, cls.refunds, cls.fail_next, cls.calls = {}, {}, {}, [], []

    def _maybe_fail(self, name):
        self.calls.append(name)
        if self.fail_next:
            raise self.fail_next.pop(0)

    # ---- test helpers (simulate the customer paying at Razorpay)
    @classmethod
    def pay(cls, order_id, *, status="captured", amount=None, method="upi", currency="INR", error_code=""):
        pid = f"pay_{next(_ids)}"
        o = cls.orders[order_id]
        cls.payments[pid] = {"id": pid, "order_id": order_id, "amount": amount if amount is not None else o["amount"], "currency": currency, "status": status,
                             "method": method, "captured": status == "captured", "error_code": error_code, "error_description": "declined" if error_code else ""}
        return pid

    # ---- gateway API
    def create_order(self, amount_paise, currency, receipt, notes=None):
        self._maybe_fail("create_order")
        oid = f"order_{next(_ids)}"
        self.orders[oid] = {"id": oid, "amount": int(amount_paise), "currency": currency, "receipt": receipt, "notes": notes or {}, "status": "created"}
        return dict(self.orders[oid])

    def fetch_order(self, order_id):
        self._maybe_fail("fetch_order")
        if order_id not in self.orders:
            raise GatewayError("not found", retryable=False, code="BAD_REQUEST_ERROR", status=400)
        return dict(self.orders[order_id])

    def fetch_payment(self, payment_id):
        self._maybe_fail("fetch_payment")
        if payment_id not in self.payments:
            raise GatewayError("not found", retryable=False, code="BAD_REQUEST_ERROR", status=400)
        return dict(self.payments[payment_id])

    def order_payments(self, order_id):
        self._maybe_fail("order_payments")
        return [dict(p) for p in self.payments.values() if p["order_id"] == order_id]

    def capture_payment(self, payment_id, amount_paise, currency):
        self._maybe_fail("capture_payment")
        self.payments[payment_id].update(status="captured", captured=True)
        return dict(self.payments[payment_id])

    def create_refund(self, payment_id, amount_paise, notes=None, receipt=""):
        self._maybe_fail("create_refund")
        p = self.payments[payment_id]
        done = sum(r["amount"] for r in self.refunds.values() if r["payment_id"] == payment_id)
        if amount_paise + done > p["amount"]:
            raise GatewayError("refund exceeds payment", retryable=False, code="BAD_REQUEST_ERROR", status=400)
        rid = f"rfnd_{next(_ids)}"
        self.refunds[rid] = {"id": rid, "payment_id": payment_id, "amount": int(amount_paise), "status": "pending", "notes": notes or {}, "receipt": receipt}
        return dict(self.refunds[rid])

    def payment_refunds(self, payment_id):
        self._maybe_fail("payment_refunds")
        return [dict(r) for r in self.refunds.values() if r["payment_id"] == payment_id]

    def fetch_refund(self, refund_id):
        self._maybe_fail("fetch_refund")
        return dict(self.refunds[refund_id])
