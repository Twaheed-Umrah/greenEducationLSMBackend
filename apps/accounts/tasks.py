import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name="apps.accounts.tasks.send_otp", bind=True, max_retries=3, default_retry_delay=20)
def send_otp(self, otp_id, encrypted_code):
    """Deliver an OTP. The code arrives encrypted; it is decrypted only here and never logged."""
    from apps.common import crypto
    from apps.engagement import providers

    from .models import OTPCode

    otp = OTPCode.objects.filter(pk=otp_id, used_at__isnull=True).first()
    if not otp:
        return "gone"
    code = crypto.decrypt(encrypted_code)
    msg = f"Your verification code is {code}. It expires in a few minutes. Never share it with anyone."
    try:
        if otp.channel == "email":
            providers.send_email(otp.target, "Your verification code", msg)
        else:
            providers.send_sms(otp.target, msg)
    except providers.DeliveryError as e:
        if e.retryable:
            raise self.retry(exc=e)
        logger.warning("OTP delivery not possible: %s", e)
        return "undeliverable"
    return "sent"


@shared_task(name="apps.accounts.tasks.cleanup_expired_otps")
def cleanup_expired_otps():
    from .models import OTPCode

    return OTPCode.objects.filter(expires_at__lt=timezone.now() - timedelta(days=1)).delete()[0]


@shared_task(name="apps.accounts.tasks.process_account_deletions")
def process_account_deletions():
    from . import services
    from .models import AccountDeletionRequest

    n = 0
    for r in AccountDeletionRequest.objects.filter(scheduled_for__lte=timezone.now(), cancelled_at__isnull=True, processed_at__isnull=True).select_related("user")[:200]:
        if r.user.status == "pending_deletion":
            services.anonymise_user(r.user)
            n += 1
        r.processed_at = timezone.now()
        r.save(update_fields=["processed_at", "updated_at"])
    return n
