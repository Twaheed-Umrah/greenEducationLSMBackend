from django.conf import settings
from django.db import models

from apps.common.models import TimeStampedModel

User = settings.AUTH_USER_MODEL


class ScheduledReport(TimeStampedModel):
    class Frequency(models.TextChoices):
        DAILY = "daily"
        WEEKLY = "weekly"
        MONTHLY = "monthly"

    name = models.CharField(max_length=120)
    report = models.CharField(max_length=40)            # key in apps.reports.registry.REPORTS
    params = models.JSONField(default=dict, blank=True)  # e.g. {"days": 30}
    fmt = models.CharField(max_length=5, choices=[("csv", "CSV"), ("xlsx", "Excel"), ("pdf", "PDF")], default="csv")
    recipients = models.JSONField(default=list)          # staff e-mail addresses only (validated against active staff users)
    frequency = models.CharField(max_length=7, choices=Frequency.choices, default=Frequency.WEEKLY)
    next_run_at = models.DateTimeField(db_index=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
