import logging

from .context import get_context
from .models import AuditLog

logger = logging.getLogger(__name__)


def log_action(actor, action: str, target=None, **metadata) -> AuditLog | None:
    """Record an audit entry. Never raises into the caller: auditing problems are logged, not fatal to the business action."""
    try:
        ctx = get_context()
        t_type = t_id = t_repr = ""
        if target is not None:
            t_type, t_id, t_repr = target.__class__.__name__, str(getattr(target, "pk", "") or ""), str(target)[:200]
        return AuditLog.objects.create(
            actor=actor if getattr(actor, "pk", None) else None, actor_email=getattr(actor, "email", "") or "", action=action[:80], target_type=t_type, target_id=t_id,
            target_repr=t_repr, metadata=AuditLog.clean_metadata(metadata), ip_address=ctx.get("ip"), user_agent=ctx.get("user_agent", ""), request_id=ctx.get("request_id", ""))
    except Exception:
        logger.exception("audit log write failed for %s", action)
        return None
