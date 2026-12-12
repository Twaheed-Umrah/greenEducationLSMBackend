import logging
from datetime import timedelta

from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.common.audit import log_action
from apps.common.exports import build
from apps.common.models import ExportJob

from . import registry
from .models import ScheduledReport

logger = logging.getLogger(__name__)
EXPORT_TTL = timedelta(days=3)
FREQ = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1), "monthly": timedelta(days=30)}


def render(key, scope, params, fmt):
    p = registry.parse_params(params)
    cols, rows = registry.run(key, scope, p)
    body, ctype, ext = build(fmt, cols, rows, registry.REPORTS[key].title)
    return body, ctype, ext, len(rows)


def request_export(user, key, fmt, params, *, scope_teacher: bool) -> ExportJob:
    if key not in registry.REPORTS or (scope_teacher and not registry.REPORTS[key].teacher):
        from apps.common.exceptions import NotFound

        raise NotFound("Unknown report.")
    registry.parse_params(params)
    job = ExportJob.objects.create(requested_by=user, kind=key, fmt=fmt, params={**params, "_scope": "teacher" if scope_teacher else "admin"})
    log_action(user, "report.export", job, report=key, fmt=fmt)
    from .tasks import run_export

    transaction.on_commit(lambda: run_export.delay(job.pk))
    return job


def run_export_job(job_id: int):
    job = ExportJob.objects.select_related("requested_by").filter(pk=job_id, status="pending").first()
    if not job:
        return
    try:
        scope = job.requested_by if job.params.get("_scope") == "teacher" else None
        params = {k: v for k, v in job.params.items() if not k.startswith("_")}
        body, _, ext, n = render(job.kind, scope, params, job.fmt)
        job.file.save(f"{job.kind}-{job.pk}.{ext}", ContentFile(body), save=False)
        job.status, job.row_count, job.expires_at = "ready", n, timezone.now() + EXPORT_TTL
        job.save()
    except Exception as e:                                  # noqa: BLE001 - recorded, never silent
        logger.exception("export %s failed", job_id)
        job.status, job.error = "failed", str(getattr(e, "message", e))[:200]
        job.save(update_fields=["status", "error", "updated_at"])


def send_scheduled() -> int:
    """Celery beat: run every due report once, advance next_run_at first (under a row lock) so a retry or second worker cannot resend it."""
    sent = 0
    now = timezone.now()
    for pk in list(ScheduledReport.objects.filter(is_active=True, next_run_at__lte=now).values_list("pk", flat=True)):
        with transaction.atomic():
            sr = ScheduledReport.objects.select_for_update(skip_locked=True).filter(pk=pk, is_active=True, next_run_at__lte=now).first()
            if not sr:
                continue
            sr.next_run_at = max(sr.next_run_at + FREQ[sr.frequency], now + timedelta(minutes=5))
            sr.last_run_at = now
            try:
                body, ctype, ext, n = render(sr.report, None, sr.params, sr.fmt)
                active = list(User.objects.filter(email__in=sr.recipients, status="active", role__in=("super_admin", "admin", "sub_admin", "support")).values_list("email", flat=True))
                if not active:
                    raise ValueError("no active staff recipients")
                msg = EmailMessage(f"[{registry.REPORTS[sr.report].title}] {sr.name}", f"Attached: {registry.REPORTS[sr.report].title} ({n} rows).", to=active)
                msg.attach(f"{sr.report}.{ext}", body, ctype)
                msg.send()
                sr.last_status, sent = f"sent {n} rows to {len(active)} recipients", sent + 1
            except Exception as e:                          # noqa: BLE001
                logger.exception("scheduled report %s failed", sr.pk)
                sr.last_status = f"failed: {str(e)[:150]}"
            sr.save(update_fields=["next_run_at", "last_run_at", "last_status", "updated_at"])
    return sent
