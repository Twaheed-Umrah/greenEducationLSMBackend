"""Razorpay adapter (REST over HTTPS, no SDK dependency). Secrets come only from settings/env and are never logged or returned.
All amounts are integer paise."""
import hashlib
import hmac
import logging

import requests
from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)
API = "https://api.razorpay.com/v1"


class GatewayError(Exception):
    def __init__(self, message, *, retryable=True, code="gateway_error", status=None):
        super().__init__(message)
        self.retryable, self.code, self.status = retryable, code, status


class GatewayNotConfigured(GatewayError):
    def __init__(self):
        super().__init__("Payment gateway is not configured.", retryable=False, code="gateway_not_configured")


def get_gateway():
    return import_string(settings.RAZORPAY_GATEWAY_CLASS)()


def _hmac(secret: str, msg: bytes) -> str:
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


class BaseGateway:
    """Signature verification is shared by the real and fake gateways, so tests exercise the real HMAC code."""

    def verify_payment_signature(self, order_id: str, payment_id: str, signature: str) -> bool:
        secret = settings.RAZORPAY_KEY_SECRET
        if not secret or not signature:
            return False
        return hmac.compare_digest(_hmac(secret, f"{order_id}|{payment_id}".encode()), signature)

    def verify_webhook_signature(self, body: bytes, signature: str) -> bool:
        secret = settings.RAZORPAY_WEBHOOK_SECRET
        if not secret or not signature:
            return False
        return hmac.compare_digest(_hmac(secret, body), signature)


class RazorpayGateway(BaseGateway):
    def __init__(self):
        if not (settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET):
            raise GatewayNotConfigured()
        self.auth = (settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
        self.timeout = settings.RAZORPAY_API_TIMEOUT_SECONDS

    def _call(self, method, path, **kw):
        try:
            r = requests.request(method, f"{API}{path}", auth=self.auth, timeout=self.timeout, **kw)
        except requests.Timeout as e:
            raise GatewayError("gateway_timeout", code="timeout") from e
        except requests.RequestException as e:
            raise GatewayError(f"gateway_unreachable: {e.__class__.__name__}", code="unreachable") from e
        if r.status_code >= 500 or r.status_code == 429:
            raise GatewayError(f"gateway_http_{r.status_code}", code="server_error", status=r.status_code)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400:
            err = (body.get("error") or {}) if isinstance(body, dict) else {}
            raise GatewayError(err.get("description", f"gateway_http_{r.status_code}")[:300], retryable=False, code=err.get("code", "bad_request"), status=r.status_code)
        return body

    def create_order(self, amount_paise, currency, receipt, notes=None):
        return self._call("POST", "/orders", json={"amount": int(amount_paise), "currency": currency, "receipt": receipt[:40], "notes": notes or {}})

    def fetch_order(self, order_id):
        return self._call("GET", f"/orders/{order_id}")

    def fetch_payment(self, payment_id):
        return self._call("GET", f"/payments/{payment_id}")

    def order_payments(self, order_id):
        return self._call("GET", f"/orders/{order_id}/payments").get("items", [])

    def capture_payment(self, payment_id, amount_paise, currency):
        return self._call("POST", f"/payments/{payment_id}/capture", json={"amount": int(amount_paise), "currency": currency})

    def create_refund(self, payment_id, amount_paise, notes=None, receipt=""):
        return self._call("POST", f"/payments/{payment_id}/refund", json={"amount": int(amount_paise), "notes": notes or {}, "receipt": receipt[:40], "speed": "normal"})

    def payment_refunds(self, payment_id):
        return self._call("GET", f"/payments/{payment_id}/refunds").get("items", [])

    def fetch_refund(self, refund_id):
        return self._call("GET", f"/refunds/{refund_id}")
