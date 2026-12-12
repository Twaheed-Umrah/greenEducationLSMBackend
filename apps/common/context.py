"""Per-request context (request id, client IP, user agent) available to audit logging without passing `request` around."""
import contextvars

_ctx = contextvars.ContextVar("request_ctx", default={})


def set_context(**kw):
    return _ctx.set({**_ctx.get(), **kw})


def reset_context(token):
    _ctx.reset(token)


def get_context() -> dict:
    return _ctx.get()


def client_ip(request) -> str | None:
    from django.conf import settings

    if settings.SECURE_PROXY_SSL_HEADER:  # only trust X-Forwarded-For when explicitly deployed behind a proxy
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if xff:
            return xff.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None
