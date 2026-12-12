import logging

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions as drf
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """Business-rule violation raised by services; mapped to the standard API error envelope."""

    def __init__(self, message="Request could not be completed.", code="error", status=400, details=None):
        super().__init__(message)
        self.message, self.code, self.status, self.details = message, code, status, details


class Conflict(ServiceError):
    def __init__(self, message="Conflict.", code="conflict", status=409, details=None):
        super().__init__(message, code, status, details)


class NotFound(ServiceError):
    def __init__(self, message="Not found.", code="not_found", status=404, details=None):
        super().__init__(message, code, status, details)


class Forbidden(ServiceError):
    def __init__(self, message="You do not have permission to perform this action.", code="permission_denied", status=403, details=None):
        super().__init__(message, code, status, details)


def envelope(code, message, details=None, status=400):
    return Response({"success": False, "error": {"code": code, "message": message, "details": details}}, status=status)


def api_exception_handler(exc, context):
    if isinstance(exc, ServiceError):
        return envelope(exc.code, exc.message, exc.details, exc.status)
    if isinstance(exc, Http404):
        return envelope("not_found", "Not found.", None, 404)
    if isinstance(exc, DjangoPermissionDenied):
        return envelope("permission_denied", "You do not have permission to perform this action.", None, 403)
    resp = exception_handler(exc, context)
    if resp is None:
        logger.exception("unhandled error in %s", context.get("view").__class__.__name__ if context.get("view") else "?")
        return envelope("server_error", "Something went wrong. Please try again.", None, 500)
    if isinstance(exc, drf.ValidationError):
        return envelope("validation_error", "Please correct the highlighted fields.", resp.data, 400)
    if isinstance(exc, (drf.NotAuthenticated, drf.AuthenticationFailed)):
        return envelope("not_authenticated", "Authentication is required or your session has expired.", None, 401)
    if isinstance(exc, drf.PermissionDenied):
        detail = getattr(exc, "detail", None)
        code = getattr(detail, "code", None) or "permission_denied"
        return envelope(code, str(detail) if detail else "You do not have permission to perform this action.", None, 403)
    if isinstance(exc, drf.Throttled):
        r = envelope("rate_limited", "Too many requests. Please slow down and try again shortly.", {"retry_after": exc.wait}, 429)
        if exc.wait:
            r["Retry-After"] = str(int(exc.wait))
        return r
    if isinstance(exc, drf.NotFound):
        return envelope("not_found", "Not found.", None, 404)
    if isinstance(exc, drf.MethodNotAllowed):
        return envelope("method_not_allowed", "Method not allowed.", None, 405)
    return envelope("error", str(getattr(exc, "detail", "Request failed.")), None, resp.status_code)
