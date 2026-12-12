import hashlib
import logging
import secrets

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import NotFound, ServiceError

from .models import ContactSubmission, NewsletterSubscriber

logger = logging.getLogger(__name__)
HOME_KEY = "cms:home:v1"
HOME_TTL = 120
CONFIRM_TTL_DAYS = 7


def invalidate_public_cache():
    cache.delete(HOME_KEY)


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _send(to, subject, body):
    from apps.engagement.providers import send_email

    try:
        send_email(to, subject, body)
    except Exception:                                    # delivery problems never break the visitor's request
        logger.exception("cms email failed")


# ------------------------------------------------------------------ contact form
def submit_contact(data: dict, ip: str | None) -> ContactSubmission:
    spam = bool(data.get("website"))                    # honeypot filled -> stored as spam, no staff notification
    c = ContactSubmission.objects.create(name=data["name"], email=data["email"].lower(), subject=data.get("subject", ""), message=data["message"], ip_address=ip,
                                         status="spam" if spam else "new")
    if not spam:
        from apps.engagement.notifications import notify_permission_holders

        try:
            notify_permission_holders("cms.view", "announcement", {"title": "New contact message", "body": (c.subject or c.message)[:120]}, dedupe_key=f"contact:{c.pk}")
        except Exception:
            logger.exception("could not notify staff of contact message")
    return c


def set_contact_status(actor, c: ContactSubmission, status: str):
    if status not in ("new", "handled", "spam"):
        raise ServiceError("Invalid status.", "invalid_status", 400)
    c.status, c.handled_by = status, (actor if status == "handled" else None)
    c.save(update_fields=["status", "handled_by", "updated_at"])
    log_action(actor, "contact.status", c, status=status)
    return c


# ------------------------------------------------------------------ newsletter (double opt-in)
def subscribe(email: str, ip: str | None) -> None:
    """Always behaves the same for the caller (no account/subscription enumeration)."""
    email = email.strip().lower()
    raw = secrets.token_urlsafe(32)
    with transaction.atomic():
        s = NewsletterSubscriber.objects.select_for_update().filter(email=email).first()
        if s and s.confirmed_at and not s.unsubscribed_at:
            return
        if s:
            s.token_hash, s.unsubscribed_at = _hash(raw), None
            s.save(update_fields=["token_hash", "unsubscribed_at", "updated_at"])
        else:
            try:
                with transaction.atomic():
                    NewsletterSubscriber.objects.create(email=email, token_hash=_hash(raw), ip_address=ip)
            except IntegrityError:
                return
    link = f"{settings.FRONTEND_URL.rstrip('/')}/newsletter/confirm?token={raw}"
    _send(email, f"Confirm your subscription to {settings.SITE_NAME}", f"Please confirm your subscription: {link}\n\nIf you did not ask for this, ignore this email.")


def confirm(raw_token: str) -> NewsletterSubscriber:
    s = NewsletterSubscriber.objects.filter(token_hash=_hash(raw_token or "x")).first() if raw_token else None
    if not s or (not s.confirmed_at and timezone.now() - s.updated_at > timezone.timedelta(days=CONFIRM_TTL_DAYS)):
        raise NotFound("This confirmation link is invalid or has expired.")
    if not s.confirmed_at:
        s.confirmed_at = timezone.now()
        s.save(update_fields=["confirmed_at", "updated_at"])
    return s


def unsubscribe_token(email: str) -> str:
    return signing.dumps(email.lower(), salt="newsletter-unsub")


def unsubscribe(token: str) -> None:
    try:
        email = signing.loads(token or "", salt="newsletter-unsub")
    except signing.BadSignature:
        raise NotFound("This unsubscribe link is invalid.")
    NewsletterSubscriber.objects.filter(email=email, unsubscribed_at__isnull=True).update(unsubscribed_at=timezone.now())
