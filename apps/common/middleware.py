import uuid

from django.conf import settings
from django.http import JsonResponse

from .context import client_ip, reset_context, set_context


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        rid = uuid.uuid4().hex[:16]
        request.request_id = rid
        tok = set_context(request_id=rid, ip=client_ip(request), user_agent=request.META.get("HTTP_USER_AGENT", "")[:300])
        try:
            resp = self.get_response(request)
        finally:
            reset_context(tok)
        resp["X-Request-ID"] = rid
        return resp


class AdminIPAllowlistMiddleware:
    """Restricts the Django admin site to configured IPs (empty list = unrestricted, e.g. local development)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        allow = settings.ADMIN_IP_ALLOWLIST
        if allow and request.path.lstrip("/").startswith(settings.ADMIN_URL) and client_ip(request) not in allow:
            return JsonResponse({"success": False, "error": {"code": "not_found", "message": "Not found.", "details": None}}, status=404)
        return self.get_response(request)
