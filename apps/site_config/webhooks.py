"""Outbound webhooks: HMAC-SHA256 signed, SSRF-guarded (no private/loopback targets, no redirects), time-boxed. Failures are recorded, never raised into business flows."""
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
from urllib.parse import urlparse

import requests
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)
EVENTS = ("webhook.test", "enrollment.created", "certificate.issued")


class UnsafeURL(ValueError):
    pass


def assert_public_url(url: str):
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        raise UnsafeURL("Webhook URLs must use https.")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise UnsafeURL("The host name could not be resolved.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise UnsafeURL("Webhook targets must be public internet hosts.")


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, ts: str, body: bytes) -> str:
    return hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()


def deliver(endpoint, event: str, payload: dict) -> str:
    body = json.dumps({"event": event, "created_at": timezone.now().isoformat(), "data": payload}, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    try:
        assert_public_url(endpoint.url)
        r = requests.post(endpoint.url, data=body, timeout=5, allow_redirects=False,
                          headers={"Content-Type": "application/json", "X-Webhook-Event": event, "X-Webhook-Timestamp": ts, "X-Webhook-Signature": f"sha256={sign(endpoint.secret, ts, body)}"})
        status = f"http {r.status_code}"
    except UnsafeURL as e:
        status = f"blocked: {e}"[:40]
    except requests.RequestException as e:
        status = f"error: {type(e).__name__}"[:40]
    endpoint.last_status = status
    endpoint.save(update_fields=["last_status", "updated_at"])
    return status


@shared_task(name="apps.site_config.webhooks.dispatch_event")
def dispatch_event(event: str, payload: dict):
    from .models import WebhookEndpoint

    for ep in WebhookEndpoint.objects.filter(is_active=True):
        if not ep.events or event in ep.events:
            deliver(ep, event, payload)


def emit(event: str, payload: dict):
    """Fire-and-forget after the surrounding transaction commits; never raises."""
    from django.db import transaction

    try:
        transaction.on_commit(lambda: dispatch_event.delay(event, payload))
    except Exception:
        logger.exception("could not queue webhook %s", event)
