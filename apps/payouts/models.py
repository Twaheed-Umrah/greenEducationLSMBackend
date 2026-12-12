from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel

User = settings.AUTH_USER_MODEL
Money = dict(max_digits=12, decimal_places=2)


class Payout(TimeStampedModel):
    class Status(models.TextChoices):
        REQUESTED = "requested"
        APPROVED = "approved"
        REJECTED = "rejected"
        PAID = "paid"
        FAILED = "failed"

    teacher = models.ForeignKey(User, on_delete=models.PROTECT, related_name="payouts")
    gross_amount = models.DecimalField(**Money)       # sum of locked earnings (teacher share, before TDS)
    tds_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    tds_amount = models.DecimalField(default=Decimal("0"), **Money)
    net_amount = models.DecimalField(**Money)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REQUESTED, db_index=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    reject_reason = models.CharField(max_length=300, blank=True)
    paid_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)  # UTR / bank reference entered by finance
    statement = models.JSONField(default=dict, blank=True)  # frozen breakdown (bank details are masked)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(gross_amount__gt=0) & Q(net_amount__gte=0), name="payout_amounts_valid")]


class TeacherEarning(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending"      # inside the refund hold window
        AVAILABLE = "available"  # can be requested
        LOCKED = "locked"        # part of a payout request
        PAID = "paid"
        REVERSED = "reversed"    # fully refunded

    teacher = models.ForeignKey(User, on_delete=models.PROTECT, related_name="earnings")
    order_item = models.OneToOneField("commerce.OrderItem", on_delete=models.PROTECT, related_name="earning")  # one earning per sale -> duplicate webhooks cannot double pay
    course = models.ForeignKey("catalog.Course", on_delete=models.PROTECT, related_name="+")
    sale_amount = models.DecimalField(**Money)           # price actually paid excluding tax
    platform_percent = models.DecimalField(max_digits=5, decimal_places=2)
    platform_fee = models.DecimalField(**Money)
    teacher_amount = models.DecimalField(**Money)
    reversed_amount = models.DecimalField(default=Decimal("0"), **Money)  # refund clawback (teacher share)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    available_at = models.DateTimeField(db_index=True)
    payout = models.ForeignKey(Payout, null=True, blank=True, on_delete=models.SET_NULL, related_name="earnings")
    buyer_country = models.CharField(max_length=2, blank=True)
    clawback_settled = models.DecimalField(default=Decimal("0"), **Money)  # part of reversed_amount already netted into a payout

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(reversed_amount__lte=models.F("teacher_amount")) & Q(teacher_amount__gte=0), name="earning_amounts_valid")]
        indexes = [models.Index(fields=["teacher", "status"])]

    @property
    def payable(self):
        return self.teacher_amount - self.reversed_amount
