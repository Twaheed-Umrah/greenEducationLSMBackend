"""Business rules for announcements, messaging, live classes, broadcasts, support tickets. Views stay thin; rules live here."""
import logging
import re
import string
from datetime import timedelta, timezone as dt_timezone

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import User
from apps.catalog import services as catalog_services
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.common.sanitize import clean_text
from apps.common.uploads import validate_upload
from apps.enrollments.models import Enrollment
from apps.enrollments.services import effective_access

from .models import Announcement, Attendance, Broadcast, LiveClass, Message, SupportTicket, TicketAttachment, TicketReply
from .notifications import DEFAULTS, notify

logger = logging.getLogger(__name__)
CHANNELS = ("in_app", "email", "sms", "whatsapp", "push")
CHUNK = 500
JOIN_EARLY = timedelta(minutes=15)
LATE_AFTER = timedelta(minutes=10)
MAX_OCCURRENCES = 52
REOPEN_WINDOW = timedelta(days=14)
MAX_ATTACHMENTS, MAX_ATTACHMENT_MB = 5, 10


# ------------------------------------------------------------------ audiences
def live_students(course):
    return User.objects.filter(status="active", pk__in=Enrollment.objects.filter(course=course, status__in=("active", "completed")).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).values("user_id"))


def audience_queryset(audience: dict | str, course=None):
    """Active users matching an audience spec. A bare string is a role shortcut ('students'|'teachers'|'all')."""
    if isinstance(audience, str):
        audience = {"role": {"students": "student", "teachers": "teacher"}.get(audience, audience)}
    if audience.get("course") or course:
        from apps.catalog.models import Course

        c = course or Course.objects.filter(pk=audience["course"]).first()
        return live_students(c) if c else User.objects.none()
    role = audience.get("role", "all")
    qs = User.objects.filter(status="active")
    if role == "all":
        return qs.filter(role__in=("student", "teacher"))
    if role not in ("student", "teacher"):
        raise ServiceError("Audience role must be student, teacher or all.", "invalid_audience", 400)
    return qs.filter(role=role)


# ------------------------------------------------------------------ announcements
def dispatch_announcement(ann: Announcement) -> int:
    """Notify the audience exactly once (dedupe key per user), in chunks. Idempotent: safe to retry."""
    if ann.notified_at:
        return 0
    qs = audience_queryset(ann.audience, ann.course)
    sent = 0
    for user in qs.iterator(chunk_size=CHUNK):
        if notify(user, "announcement", {"title": ann.title, "body": ann.body[:500]}, dedupe_key=f"announcement:{ann.pk}", data={"announcement_id": ann.pk, "course_id": ann.course_id}):
            sent += 1
    Announcement.objects.filter(pk=ann.pk).update(notified_at=timezone.now())
    return sent


def publish_announcement(actor, ann: Announcement):
    """Immediately dispatch unless scheduled for later (the sweeper task sends scheduled ones when due)."""
    log_action(actor, "announcement.create", ann, course=ann.course_id, scheduled=bool(ann.publish_at and ann.publish_at > timezone.now()))
    if not ann.publish_at or ann.publish_at <= timezone.now():
        from .tasks import send_announcement

        transaction.on_commit(lambda: send_announcement.delay(ann.pk))


# ------------------------------------------------------------------ messaging
def _staff_of(course):
    ids = {course.teacher_id}
    ids.update(course.staff.values_list("user_id", flat=True))
    return ids


def assert_can_message(sender, recipient, course):
    """Direct messages exist only between a course's enrolled learner and its teaching staff, and only where the teacher enabled them."""
    if course is None or sender.pk == recipient.pk:
        raise ServiceError("Choose a course and a different recipient.", "invalid_recipient", 400)
    if not course.allow_messages:
        raise Forbidden("Messaging is disabled for this course.", "messaging_disabled")
    staff = _staff_of(course)

    def learner(u):
        e = Enrollment.objects.filter(user=u, course=course, status__in=("active", "completed")).first()
        return bool(e and effective_access(e))

    ok = (sender.pk in staff and learner(recipient)) or (recipient.pk in staff and learner(sender))
    if not ok or recipient.status != "active":
        raise Forbidden("You can only message the teaching staff or learners of a course you are both part of.", "messaging_not_allowed")


def send_message(sender, recipient, course, body):
    body = clean_text(body)[:3000]
    if not body:
        raise ServiceError("Message cannot be empty.", "empty_message", 400)
    assert_can_message(sender, recipient, course)
    return Message.objects.create(sender=sender, recipient=recipient, course=course, body=body)


# ------------------------------------------------------------------ live classes
def create_live_classes(actor, course, data: dict, repeat: dict | None):
    """One class, or a bounded recurring series (daily/weekly, 2..52 occurrences)."""
    n, step = 1, None
    if repeat:
        n = int(repeat.get("count", 0))
        step = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1)}.get(repeat.get("frequency"))
        if step is None or not 2 <= n <= MAX_OCCURRENCES:
            raise ServiceError(f"repeat needs frequency daily|weekly and a count between 2 and {MAX_OCCURRENCES}.", "invalid_repeat", 400)
    out = []
    with transaction.atomic():
        for i in range(n):
            title = data["title"] if n == 1 else f"{data['title']} ({i + 1}/{n})"
            out.append(LiveClass.objects.create(course=course, created_by=actor, **{**data, "title": title, "start_at": data["start_at"] + (step * i if step else timedelta())}))
        log_action(actor, "live_class.create", out[0], course=course.pk, count=n)
    return out


def cancel_live_class(actor, lc: LiveClass, reason: str = ""):
    with transaction.atomic():
        lc = LiveClass.objects.select_for_update().get(pk=lc.pk)
        if lc.is_cancelled:
            return lc
        lc.is_cancelled = True
        lc.save(update_fields=["is_cancelled", "updated_at"])
        log_action(actor, "live_class.cancel", lc, reason=reason)
    for u in live_students(lc.course).iterator(chunk_size=CHUNK):
        notify(u, "announcement", {"title": f"Cancelled: {lc.title}", "body": f"The live class '{lc.title}' scheduled for {lc.start_at:%d %b %Y %H:%M} UTC was cancelled. {clean_text(reason)}".strip()},
               dedupe_key=f"live-cancel:{lc.pk}")
    return lc


def join_live_class(user, lc: LiveClass) -> dict:
    """The meeting link is released only to entitled people inside the join window. Entitlement is re-checked on every call."""
    course = lc.course
    staff = user.pk in _staff_of(course)
    if not staff:
        e = Enrollment.objects.filter(user=user, course=course, status__in=("active", "completed")).first()
        if not e or not effective_access(e):
            raise NotFound("Live class not found.")
    if lc.is_cancelled:
        raise Conflict("This class was cancelled.", "class_cancelled")
    now = timezone.now()
    end = lc.start_at + timedelta(minutes=lc.duration_minutes)
    if now < lc.start_at - JOIN_EARLY:
        raise Conflict("This class has not opened yet.", "class_not_open", details={"opens_at": (lc.start_at - JOIN_EARLY).isoformat()})
    if now > end:
        raise Conflict("This class has ended.", "class_ended")
    if not staff:
        if lc.max_attendees and Attendance.objects.filter(live_class=lc).exclude(user=user).count() >= lc.max_attendees:
            raise Conflict("This class is full.", "class_full")
        att, _ = Attendance.objects.get_or_create(live_class=lc, user=user, defaults={"status": "late" if now > lc.start_at + LATE_AFTER else "present", "joined_at": now})
        if att.joined_at is None:
            Attendance.objects.filter(pk=att.pk).update(joined_at=now)
    return {"join_url": lc.join_url, "provider": lc.provider, "starts_at": lc.start_at, "ends_at": end}


def mark_attendance(actor, lc: LiveClass, user_id: int, status: str):
    if status not in ("present", "late", "absent"):
        raise ServiceError("Invalid status.", "invalid_status", 400)
    if not live_students(lc.course).filter(pk=user_id).exists() and not Enrollment.objects.filter(user_id=user_id, course=lc.course).exists():
        raise NotFound("That learner is not enrolled in this course.")
    att, _ = Attendance.objects.update_or_create(live_class=lc, user_id=user_id, defaults={"status": status, "marked_by": actor})
    log_action(actor, "attendance.mark", att, live_class=lc.pk, user=user_id, status=status)
    return att


# ---- calendar feed (ICS). Tokens are signed, per-user and revocable by changing the user's tokens_valid_after.
def calendar_token(user) -> str:
    return signing.dumps({"u": user.pk, "t": int((user.tokens_valid_after or user.date_joined).timestamp())}, salt="ics-feed")


def user_from_calendar_token(token: str):
    try:
        d = signing.loads(token, salt="ics-feed", max_age=365 * 86400)
    except signing.BadSignature:
        return None
    u = User.objects.filter(pk=d.get("u"), status="active").first()
    return u if u and int((u.tokens_valid_after or u.date_joined).timestamp()) == d.get("t") else None


def _ics_escape(s: str) -> str:
    return re.sub(r"([,;\\])", r"\\\1", s).replace("\r", "").replace("\n", "\\n")


def build_ics(classes) -> str:
    """RFC 5545 calendar. Deliberately contains no meeting links (the feed URL is a bearer token; links are released only by the join API)."""
    fmt = lambda d: d.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{settings.SITE_NAME}//Live classes//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for c in classes:
        lines += ["BEGIN:VEVENT", f"UID:live-class-{c.pk}@{settings.SITE_NAME.lower().replace(' ', '')}", f"DTSTAMP:{fmt(timezone.now())}", f"DTSTART:{fmt(c.start_at)}",
                  f"DTEND:{fmt(c.start_at + timedelta(minutes=c.duration_minutes))}", f"SUMMARY:{_ics_escape(c.title)}",
                  f"DESCRIPTION:{_ics_escape('Course: ' + c.course.title + '. Join from your course page.')}", f"STATUS:{'CANCELLED' if c.is_cancelled else 'CONFIRMED'}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ------------------------------------------------------------------ broadcasts
def validate_channels(channels):
    if not channels or any(c not in CHANNELS for c in channels):
        raise ServiceError(f"channels must be a non-empty subset of {list(CHANNELS)}.", "invalid_channels", 400)
    return list(dict.fromkeys(channels))


def send_broadcast(b: Broadcast) -> int:
    """Chunked, idempotent fan-out (dedupe key per user per broadcast). The state change is claimed under a lock so it runs once."""
    with transaction.atomic():
        b = Broadcast.objects.select_for_update().get(pk=b.pk)
        if b.status not in ("draft", "scheduled"):
            return 0
        b.status = "sending"
        b.save(update_fields=["status", "updated_at"])
    sent = 0
    try:
        for user in audience_queryset(b.audience).iterator(chunk_size=CHUNK):
            if notify(user, "announcement", {"title": b.title, "body": b.body[:1000]}, dedupe_key=f"broadcast:{b.pk}", channels=b.channels, data={"broadcast_id": b.pk}):
                sent += 1
        Broadcast.objects.filter(pk=b.pk).update(status="sent", sent_at=timezone.now(), recipient_count=sent)
    except Exception:
        Broadcast.objects.filter(pk=b.pk).update(status="failed", recipient_count=sent)
        logger.exception("broadcast %s failed", b.pk)
        raise
    return sent


# ------------------------------------------------------------------ notification templates
def placeholders_for(key: str) -> set:
    return {"name"} | {f for _, f, _, _ in string.Formatter().parse(DEFAULTS[key][1] + DEFAULTS[key][2]) if f}


def validate_template_text(text: str, key: str):
    """Only plain {placeholder} fields are allowed (no attribute/index access, no format specs/conversions), and only for placeholders the
    key's default template uses or the common ones. Prevents format-string information leaks."""
    allowed = placeholders_for(key)
    for _, field, spec, conv in string.Formatter().parse(text):
        if field is None:
            continue
        if not re.fullmatch(r"[a-z_]+", field or "") or spec or conv:
            raise ServiceError(f"Invalid placeholder '{{{field}}}': use simple names like {{name}}.", "invalid_template", 400)
        if field not in allowed:
            raise ServiceError(f"Unknown placeholder '{{{field}}}' for {key}. Allowed: {sorted(allowed)}.", "invalid_template", 400)


# ------------------------------------------------------------------ support tickets
def _store_attachments(ticket, reply, files, actor):
    files = list(files or [])
    if len(files) > MAX_ATTACHMENTS:
        raise ServiceError(f"At most {MAX_ATTACHMENTS} attachments per message.", "too_many_files", 400)
    for f in files:
        ext = (f.name.rsplit(".", 1)[-1] or "").lower()
        name = validate_upload(f, "image" if ext in ("jpg", "jpeg", "png", "webp", "gif") else "document", max_mb=MAX_ATTACHMENT_MB)
        TicketAttachment.objects.create(ticket=ticket, reply=reply, uploaded_by=actor, file=f, original_name=name, size_bytes=f.size)


@transaction.atomic
def open_ticket(user, *, subject, body, category="other", priority="normal", course=None, order=None, files=None) -> SupportTicket:
    subject, body = clean_text(subject)[:200], clean_text(body)[:5000]
    if not subject or not body:
        raise ServiceError("Subject and message are required.", "invalid_ticket", 400)
    if order is not None and order.user_id != user.pk:
        raise NotFound("Order not found.")
    t = SupportTicket.objects.create(user=user, subject=subject, category=category, priority=priority, course=course, order=order)
    r = TicketReply.objects.create(ticket=t, author=user, body=body)
    _store_attachments(t, r, files, user)
    log_action(user, "ticket.open", t, category=category)
    try:
        from .notifications import notify_permission_holders

        notify_permission_holders("ticket.manage", "announcement", {"title": f"New support ticket {t.number}", "body": subject}, dedupe_key=f"ticket-new:{t.pk}")
    except Exception:
        logger.exception("could not notify support staff")
    return t


@transaction.atomic
def add_reply(actor, ticket: SupportTicket, body: str, *, staff: bool, internal=False, files=None) -> TicketReply:
    t = SupportTicket.objects.select_for_update().get(pk=ticket.pk)
    body = clean_text(body)[:5000]
    if not body:
        raise ServiceError("Message cannot be empty.", "empty_message", 400)
    if internal and not staff:
        raise Forbidden("Only staff can add internal notes.", "permission_denied")
    if t.status == "closed" and not internal:
        raise Conflict("This ticket is closed. Reopen it to reply.", "ticket_closed")
    r = TicketReply.objects.create(ticket=t, author=actor, body=body, is_internal=internal)
    _store_attachments(t, r, files, actor)
    fields = ["updated_at"]
    if staff and not internal:
        if t.first_response_at is None:
            t.first_response_at = timezone.now()
            fields.append("first_response_at")
        if t.status in ("open", "resolved"):
            t.status = "pending"
            fields.append("status")
        notify(t.user, "ticket_reply", {"ticket": t.number}, dedupe_key=f"ticket-reply:{r.pk}")
    elif not staff:
        if t.status in ("pending", "resolved"):
            t.status = "open"
            fields.append("status")
        if t.assigned_to_id:
            notify(t.assigned_to, "ticket_reply", {"ticket": t.number}, dedupe_key=f"ticket-reply:{r.pk}")
    t.save(update_fields=fields)
    return r


@transaction.atomic
def set_ticket_status(actor, ticket: SupportTicket, status: str, *, staff: bool) -> SupportTicket:
    t = SupportTicket.objects.select_for_update().get(pk=ticket.pk)
    if status not in ("open", "pending", "resolved", "closed"):
        raise ServiceError("Invalid status.", "invalid_status", 400)
    if not staff:
        if status == "closed" and t.status != "closed":
            pass
        elif status == "open" and t.status in ("resolved", "closed"):
            if t.status == "closed" and t.closed_at and timezone.now() - t.closed_at > REOPEN_WINDOW:
                raise Conflict(f"Tickets can be reopened within {REOPEN_WINDOW.days} days of closing. Please open a new ticket.", "reopen_window_passed")
        else:
            raise Forbidden("You cannot set that status.", "permission_denied")
    t.status = status
    t.closed_at = timezone.now() if status == "closed" else None
    t.save(update_fields=["status", "closed_at", "updated_at"])
    log_action(actor, "ticket.status", t, status=status)
    return t


@transaction.atomic
def assign_ticket(actor, ticket: SupportTicket, assignee):
    from apps.rbac.services import user_has_perm

    if assignee is not None and not (assignee.status == "active" and user_has_perm(assignee, "ticket.manage")):
        raise ServiceError("The assignee must be an active staff member who can manage tickets.", "invalid_assignee", 400)
    t = SupportTicket.objects.select_for_update().get(pk=ticket.pk)
    t.assigned_to = assignee
    t.save(update_fields=["assigned_to", "updated_at"])
    log_action(actor, "ticket.assign", t, assignee=getattr(assignee, "pk", None))
    return t
