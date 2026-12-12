"""Notification engine: templates (code defaults, DB-overridable) -> Notification row -> per-channel DeliveryLog -> async delivery.
Failures are recorded and retried; they never propagate into the business flow that raised the notification."""
import logging

from django.conf import settings
from django.db import IntegrityError, transaction

from apps.accounts.models import User

from .models import DeliveryLog, Notification, NotificationTemplate

logger = logging.getLogger(__name__)

# key -> (category, title, body, default channels). Placeholders use {name}; missing placeholders render as empty text.
DEFAULTS = {
    "welcome": ("account", "Welcome to the platform", "Hi {name}, your account is ready.", ["in_app", "email"]),
    "enrollment_confirmed": ("enrollment", "You're enrolled in {course}", "Your enrollment in {course} is active. Start learning any time.", ["in_app", "email"]),
    "payment_success": ("payment", "Payment received", "We received {amount} for order {order}. Your invoice is available in your account.", ["in_app", "email"]),
    "payment_failed": ("payment", "Payment failed", "Your payment for order {order} did not go through. No money was taken, or it will be refunded automatically.", ["in_app", "email"]),
    "refund_update": ("payment", "Refund {status}", "Your refund of {amount} for order {order} is {status}.", ["in_app", "email"]),
    "certificate_issued": ("certificate", "Your certificate is ready", "Congratulations! Your certificate for {course} is ready to download.", ["in_app", "email"]),
    "course_completed": ("progress", "Course completed", "You have completed {course}.", ["in_app", "email"]),
    "course_submitted": ("course_review", "Course awaiting approval", "{course} was submitted for approval.", ["in_app", "email"]),
    "course_review": ("course_review", "Course review: {decision}", "Your course {course} was reviewed: {decision}. {comments}", ["in_app", "email"]),
    "new_enrollment_teacher": ("enrollment", "New student in {course}", "A new student enrolled in {course}.", ["in_app"]),
    "assignment_due": ("assignment", "Assignment due soon", "{assignment} in {course} is due {due}.", ["in_app", "email"]),
    "assignment_graded": ("assignment", "Assignment graded", "Your submission for {assignment} was graded: {score}.", ["in_app", "email"]),
    "quiz_graded": ("assessment", "Quiz result", "You scored {score} on {quiz}.", ["in_app"]),
    "live_class_reminder": ("live_class", "Live class starting soon", "{title} starts at {start}.", ["in_app", "email"]),
    "announcement": ("announcement", "{title}", "{body}", ["in_app", "email"]),
    "inactivity": ("progress", "We miss you", "You haven't studied for a while. Pick up where you left off in {course}.", ["in_app", "email"]),
    "ticket_reply": ("support", "Reply on your support ticket", "There is a new reply on ticket {ticket}.", ["in_app", "email"]),
    "payout_update": ("payout", "Payout {status}", "Your payout of {amount} is {status}.", ["in_app", "email"]),
    "teacher_decision": ("account", "Teacher application {decision}", "Your teacher application was {decision}. {comments}", ["in_app", "email"]),
    "badge_awarded": ("gamification", "New badge: {badge}", "You earned the {badge} badge.", ["in_app"]),
    "course_expiring": ("enrollment", "Course access expiring", "Your access to {course} expires on {expires}.", ["in_app", "email"]),
}
# Transactional categories: email cannot be switched off by preference (receipts, security, legal).
ALWAYS_EMAIL = {"payment", "certificate", "account"}


class _Safe(dict):
    def __missing__(self, k):
        return ""


def render(key: str, ctx: dict, channel: str, language: str = "en"):
    tpl = NotificationTemplate.objects.filter(key=key, channel=channel, language=language, is_active=True).first() or \
        NotificationTemplate.objects.filter(key=key, channel=channel, language="en", is_active=True).first()
    d = DEFAULTS.get(key)
    if tpl:
        subject, body = tpl.subject, tpl.body
    elif d:
        subject, body = d[1], d[2]
    else:
        raise KeyError(f"unknown notification key {key}")
    safe = _Safe({k: ("" if v is None else v) for k, v in ctx.items()})
    return subject.format_map(safe), body.format_map(safe)


def _wants(user: User, category: str, channel: str) -> bool:
    if channel == "in_app":
        return True
    prefs = getattr(getattr(user, "profile", None), "notification_preferences", None) or {}
    pref = prefs.get(category, {}).get(channel)
    if pref is not None:
        return bool(pref) or (channel == "email" and category in ALWAYS_EMAIL)
    if channel == "email":
        return True
    return False  # sms / whatsapp / push are opt-in


def _address_ok(user: User, channel: str) -> bool:
    if channel == "email":
        return bool(user.email and user.email_verified_at)
    if channel in ("sms", "whatsapp"):
        return bool(user.mobile and user.mobile_verified_at)
    if channel == "push":
        return user.device_tokens.exists()
    return True


def notify(user: User, key: str, ctx: dict | None = None, *, dedupe_key: str = "", channels: list[str] | None = None, data: dict | None = None):
    """Create the notification and queue delivery after the surrounding transaction commits. Returns None on duplicate."""
    ctx = {"name": user.name, **(ctx or {})}
    d = DEFAULTS.get(key)
    category = d[0] if d else "general"
    channels = channels or (d[3] if d else ["in_app"])
    title, body = render(key, ctx, "in_app")
    try:
        with transaction.atomic():
            n = Notification.objects.create(user=user, category=category, key=key, title=title[:200], body=body, data=data or {}, dedupe_key=dedupe_key)
    except IntegrityError:
        return None  # same event notified before (retried webhook/task)
    logs = []
    for ch in channels:
        if ch == "in_app":
            logs.append(DeliveryLog(notification=n, channel="in_app", status="sent"))
        elif not _wants(user, category, ch):
            logs.append(DeliveryLog(notification=n, channel=ch, status="skipped", error="user_preference"))
        elif not _address_ok(user, ch):
            logs.append(DeliveryLog(notification=n, channel=ch, status="skipped", error="no_verified_address"))
        else:
            logs.append(DeliveryLog(notification=n, channel=ch, status="pending"))
    created = DeliveryLog.objects.bulk_create(logs)
    pending = [l.pk for l in created if l.status == "pending"]
    if pending:
        from .tasks import deliver

        def _queue():
            for pk in pending:
                try:
                    deliver.delay(pk)
                except Exception:  # broker down: left pending, picked up by retry_failed_deliveries
                    logger.exception("could not queue delivery %s", pk)

        transaction.on_commit(_queue)
    return n


def notify_permission_holders(permission: str, key: str, ctx: dict | None = None, *, dedupe_key: str = ""):
    """Notify every active user whose role grants `permission` (e.g. course approvers)."""
    from apps.rbac.services import user_has_perm

    for u in User.objects.filter(status="active", role__in=["super_admin", "admin", "sub_admin"]):
        if user_has_perm(u, permission):
            notify(u, key, ctx, dedupe_key=f"{dedupe_key}:{u.pk}" if dedupe_key else "", channels=["in_app", "email"])


def notify_many(users, key, ctx=None, *, dedupe_prefix="", channels=None):
    sent = 0
    for u in users:
        if notify(u, key, ctx, dedupe_key=f"{dedupe_prefix}:{u.pk}" if dedupe_prefix else "", channels=channels):
            sent += 1
    return sent
