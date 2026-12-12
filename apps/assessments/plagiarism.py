"""Plagiarism checking is an optional integration. No provider is bundled, and no score is ever invented: when PLAGIARISM_PROVIDER is empty
the submission's plagiarism_score stays NULL and its status is 'not_configured'. A deployment can plug a provider in with `register_adapter`."""
import logging
from decimal import Decimal

from django.conf import settings

logger = logging.getLogger(__name__)
_ADAPTERS = {}  # provider name -> callable(submission) -> Decimal 0..100


def register_adapter(name: str, fn):
    _ADAPTERS[name] = fn


def _provider() -> str:
    return getattr(settings, "PLAGIARISM_PROVIDER", "") or ""


def configured() -> bool:
    return bool(_provider() and getattr(settings, "PLAGIARISM_API_KEY", ""))


def provider_status() -> dict:
    name = _provider()
    return {"configured": configured(), "provider": name or None, "adapter_available": bool(name and name in _ADAPTERS)}


def check_submission(submission_id) -> str:
    """Returns the resulting status and stores it on the submission."""
    from .models import Submission

    def done(status, score=None):
        Submission.objects.filter(pk=submission_id).update(plagiarism_status=status, plagiarism_score=score)
        return status

    if not configured():
        return done("not_configured")
    fn = _ADAPTERS.get(_provider())
    if not fn:
        logger.warning("PLAGIARISM_PROVIDER=%s has no adapter in this release; submission %s was not checked.", _provider(), submission_id)
        return done("unsupported_provider")
    sub = Submission.objects.filter(pk=submission_id).prefetch_related("files").first()
    if not sub:
        return "missing"
    try:
        score = Decimal(str(fn(sub))).quantize(Decimal("0.01"))
        if not (Decimal("0") <= score <= Decimal("100")):
            raise ValueError("score out of range")
    except Exception:
        logger.exception("plagiarism check failed for submission %s", submission_id)
        return done("failed")
    return done("checked", score)
