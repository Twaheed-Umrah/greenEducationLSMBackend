import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from . import providers
from .models import DeliveryLog, LiveClass

logger = logging.getLogger(__name__)


@shared_task(name="apps.engagement.tasks.deliver", bind=True, max_retries=None)
def deliver(self, delivery_id):
    """Deliver one DeliveryLog row. Provider failures are recorded; retryable ones back off and are re-picked by the sweeper."""
    log = DeliveryLog.objects.select_related("notification__user").filter(pk=delivery_id).first()
    if not log or log.status in ("sent", "skipped"):
        return "noop"
    n, user = log.notification, log.notification.user
    log.attempts += 1
    try:
        subject, body = n.title, n.body
        if log.channel == "email":
            ref = providers.send_email(user.email, subject, body)
        elif log.channel == "sms":
            ref = providers.send_sms(user.mobile, body[:300])
        elif log.channel == "whatsapp":
            ref = providers.send_whatsapp(user.mobile, body[:1000])
        elif log.channel == "push":
            ref = ""
            for d in user.device_tokens.all():
                ref = providers.send_push(d.token, subject, body, n.data)
        else:
            raise providers.DeliveryError("unknown_channel", retryable=False)
        log.status, log.sent_at, log.provider_ref, log.error = "sent", timezone.now(), (ref or "")[:120], ""
    except providers.DeliveryError as e:
        log.error, log.retryable = str(e)[:300], e.retryable
        log.status = "failed"
    except Exception as e:  # never leak details to the user; keep the class name for diagnostics
        logger.exception("delivery crashed")
        log.status, log.error = "failed", f"unexpected_{e.__class__.__name__}"
    log.save()
    return log.status


@shared_task(name="apps.engagement.tasks.retry_failed_deliveries")
def retry_failed_deliveries():
    """Re-queue retryable failures (and deliveries stuck pending because the broker was down) up to the attempt cap."""
    cap = settings.NOTIFICATION_MAX_DELIVERY_ATTEMPTS
    stale = timezone.now() - timedelta(minutes=5)
    qs = DeliveryLog.objects.filter(attempts__lt=cap, retryable=True, updated_at__lt=stale).filter(status__in=["failed", "pending"])[:500]
    ids = list(qs.values_list("pk", flat=True))
    for pk in ids:
        deliver.delay(pk)
    return len(ids)


@shared_task(name="apps.engagement.tasks.send_live_class_reminders")
def send_live_class_reminders():
    from apps.enrollments.models import Enrollment

    from .notifications import notify

    now = timezone.now()
    soon = LiveClass.objects.filter(is_cancelled=False, reminder_sent=False, start_at__gt=now, start_at__lte=now + timedelta(hours=1))
    count = 0
    for lc in soon:
        for e in Enrollment.objects.filter(course=lc.course, status="active").select_related("user"):
            notify(e.user, "live_class_reminder", {"title": lc.title, "start": timezone.localtime(lc.start_at).strftime("%d %b %H:%M")}, dedupe_key=f"live:{lc.pk}")
            count += 1
        lc.reminder_sent = True
        lc.save(update_fields=["reminder_sent"])
    return count


@shared_task(name="apps.engagement.tasks.send_inactivity_reminders")
def send_inactivity_reminders():
    from apps.enrollments.models import Enrollment

    from .notifications import notify

    days = getattr(settings, "INACTIVITY_REMINDER_DAYS", 7)
    cutoff = timezone.now() - timedelta(days=days)
    qs = Enrollment.objects.filter(status="active", progress_percent__lt=100, last_accessed_at__lt=cutoff).select_related("user", "course")[:1000]
    n = 0
    for e in qs:
        # at most one reminder per enrollment per week
        wk = timezone.localdate().isocalendar()
        if notify(e.user, "inactivity", {"course": e.course.title}, dedupe_key=f"inactive:{e.pk}:{wk[0]}-{wk[1]}"):
            n += 1
    return n


@shared_task(name="apps.engagement.tasks.update_learning_streaks")
def update_learning_streaks():
    from .gamification import reset_broken_streaks

    return reset_broken_streaks()


@shared_task(name="apps.engagement.tasks.send_announcement")
def send_announcement(announcement_id):
    from . import services
    from .models import Announcement

    ann = Announcement.objects.filter(pk=announcement_id).select_related("course").first()
    return services.dispatch_announcement(ann) if ann else 0


@shared_task(name="apps.engagement.tasks.dispatch_due_announcements")
def dispatch_due_announcements():
    """Sweeper: sends scheduled announcements whose time has come (safe to run repeatedly)."""
    from .models import Announcement

    ids = list(Announcement.objects.filter(notified_at__isnull=True, publish_at__lte=timezone.now()).values_list("pk", flat=True)[:200])
    for i in ids:
        send_announcement.delay(i)
    return len(ids)


@shared_task(name="apps.engagement.tasks.send_broadcast")
def send_broadcast(broadcast_id):
    from . import services
    from .models import Broadcast

    b = Broadcast.objects.filter(pk=broadcast_id).first()
    return services.send_broadcast(b) if b else 0


@shared_task(name="apps.engagement.tasks.dispatch_due_broadcasts")
def dispatch_due_broadcasts():
    from .models import Broadcast

    ids = list(Broadcast.objects.filter(status="scheduled", scheduled_at__lte=timezone.now()).values_list("pk", flat=True)[:50])
    for i in ids:
        send_broadcast.delay(i)
    return len(ids)
