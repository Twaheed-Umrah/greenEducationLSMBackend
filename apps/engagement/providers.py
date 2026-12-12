"""Delivery providers. Email goes through Django's configured backend; SMS/WhatsApp through Twilio when configured.
Nothing is faked: an unconfigured channel raises DeliveryError(retryable=False) which is recorded on the DeliveryLog."""
import logging

import requests
from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    def __init__(self, message, retryable=True):
        super().__init__(message)
        self.retryable = retryable


def send_email(to: str, subject: str, body: str, html: str | None = None) -> str:
    if not to:
        raise DeliveryError("no_recipient", retryable=False)
    try:
        send_mail(subject[:200], body, settings.DEFAULT_FROM_EMAIL, [to], html_message=html, fail_silently=False)
    except Exception as e:
        raise DeliveryError(f"email_error_{e.__class__.__name__}") from e
    return "smtp"


def _twilio(to: str, body: str, sender: str) -> str:
    try:
        sid, token = settings.SMS_API_KEY.split(":", 1)
    except ValueError:
        raise DeliveryError("sms_provider_misconfigured", retryable=False)
    try:
        r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", auth=(sid, token), data={"To": to, "From": sender, "Body": body}, timeout=10)
    except requests.RequestException as e:
        raise DeliveryError(f"provider_unreachable_{e.__class__.__name__}") from e
    if r.status_code >= 500 or r.status_code == 429:
        raise DeliveryError(f"provider_error_{r.status_code}")
    if r.status_code >= 400:
        raise DeliveryError(f"provider_rejected_{r.status_code}", retryable=False)
    return r.json().get("sid", "")


def send_sms(to: str, body: str):
    if settings.SMS_PROVIDER == "twilio" and settings.SMS_API_KEY and settings.SMS_FROM:
        return _twilio(to, body, settings.SMS_FROM)
    raise DeliveryError("sms_provider_not_configured", retryable=False)


def send_whatsapp(to: str, body: str):
    if settings.SMS_PROVIDER == "twilio" and settings.SMS_API_KEY and settings.WHATSAPP_FROM:
        return _twilio(f"whatsapp:{to}", body, f"whatsapp:{settings.WHATSAPP_FROM}")
    raise DeliveryError("whatsapp_provider_not_configured", retryable=False)


def send_push(token: str, title: str, body: str, data: dict | None = None):
    raise DeliveryError("push_provider_not_configured", retryable=False)
