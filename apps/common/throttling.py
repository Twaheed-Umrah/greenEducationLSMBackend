import logging

from django.conf import settings
from rest_framework.throttling import ScopedRateThrottle

logger = logging.getLogger(__name__)


class SafeScopedRateThrottle(ScopedRateThrottle):
    """Scoped throttle that FAILS OPEN if the cache is unreachable (an outage must not lock every user out)
    and can be globally disabled (tests)."""

    def allow_request(self, request, view):
        if not settings.THROTTLE_ENABLED:
            return True
        methods = getattr(view, "throttle_methods", None)
        if methods and request.method not in methods:
            return True
        try:
            return super().allow_request(request, view)
        except Exception:
            logger.warning("throttle backend unavailable; allowing request", exc_info=True)
            return True


def throttled(scope=None, methods=None, **scopes):
    """Class decorator: attach scoped throttling to an APIView/ViewSet. `scopes` maps HTTP method (lowercase) -> scope."""

    def deco(cls):
        cls.throttle_classes = list(getattr(cls, "throttle_classes", [])) + [SafeScopedRateThrottle]
        if scope:
            cls.throttle_scope = scope
        if methods:
            cls.throttle_methods = tuple(m.upper() for m in methods)
        if scopes:
            cls.throttle_scopes = scopes
        return cls

    return deco
