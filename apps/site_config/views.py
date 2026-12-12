import hashlib
from datetime import date

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.exceptions import NotFound, ServiceError
from apps.common.exports import export_response
from apps.common.models import AuditLog
from apps.common.permissions import require
from apps.common.throttling import throttled
from apps.engagement.serializers import passthrough

from . import apikeys, services, webhooks
from .models import ApiKey, FeatureToggle, WebhookEndpoint
from .serializers import ApiKeySerializer, AuditLogSerializer, WebhookSerializer

Obj = passthrough


def P(code):
    return [IsAuthenticated, require(code)]


# ------------------------------------------------------------------ settings
class SettingsView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("settings.manage")()]

    @extend_schema(tags=["Admin: settings"], summary="Editable platform settings with current values (secrets are never stored or returned here: they live in environment variables)", responses=Obj("Settings"))
    def get(self, request):
        return Response(services.all_settings())

    @extend_schema(tags=["Admin: settings"], summary="Update one or more settings atomically: {key: value}", request=Obj("SettingsIn"), responses=Obj("Settings"))
    def put(self, request):
        if not isinstance(request.data, dict) or not request.data:
            raise ServiceError("Send an object of {setting: value}.", "validation_error", 400)
        clean, errors = {}, {}
        for k, v in request.data.items():
            try:
                clean[k] = services.validate_setting(k, v)
            except KeyError:
                errors[k] = ["Unknown setting."]
            except ValueError as e:
                errors[k] = [str(e)]
        if errors:
            raise ServiceError("Some settings are invalid.", "validation_error", 400, errors)
        before = {r["key"]: r["value"] for r in services.all_settings() if r["key"] in clean}
        with transaction.atomic():
            for k, v in clean.items():
                services.set_setting(k, v, request.user)
            log_action(request.user, "settings.update", None, changes={k: {"from": before.get(k), "to": v} for k, v in clean.items()})
        return Response(services.all_settings())


class FeaturesView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("settings.manage")()]

    @extend_schema(tags=["Admin: settings"], summary="Feature toggles (maintenance_mode, registration_open, ...)", responses=Obj("Features"))
    def get(self, request):
        keys = sorted(set(__import__("django.conf", fromlist=["settings"]).settings.FEATURE_DEFAULTS) | set(FeatureToggle.objects.values_list("key", flat=True)))
        return Response({k: services.feature_enabled(k) for k in keys})

    @extend_schema(tags=["Admin: settings"], summary="Set toggles: {key: true|false}", request=Obj("FeaturesIn"), responses=Obj("Features"))
    def put(self, request):
        from django.conf import settings

        known = set(settings.FEATURE_DEFAULTS)
        if not isinstance(request.data, dict) or not request.data:
            raise ServiceError("Send an object of {toggle: true|false}.", "validation_error", 400)
        errs = {k: ["Unknown toggle."] for k in request.data if k not in known}
        errs.update({k: ["Must be true or false."] for k, v in request.data.items() if not isinstance(v, bool)})
        if errs:
            raise ServiceError("Invalid toggles.", "validation_error", 400, errs)
        with transaction.atomic():
            for k, v in request.data.items():
                services.set_feature(k, v, request.user)
            log_action(request.user, "feature.toggle", None, changes=dict(request.data))
        return self.get(request)


class MaintenanceView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("settings.manage")()]

    @extend_schema(tags=["Admin: settings"], summary="Maintenance mode state", responses=Obj("Maintenance"))
    def get(self, request):
        return Response({"enabled": services.feature_enabled("maintenance_mode"), "message": services.get_setting("maintenance_message")})

    @extend_schema(tags=["Admin: settings"], summary="Turn maintenance mode on/off (admin, auth and payment-webhook endpoints keep working)", request=Obj("MaintenanceIn"), responses=Obj("Maintenance"))
    def put(self, request):
        enabled = request.data.get("enabled")
        if not isinstance(enabled, bool):
            raise ServiceError("enabled must be true or false.", "validation_error", 400)
        if "message" in request.data:
            services.set_setting("maintenance_message", services.validate_setting("maintenance_message", request.data["message"]), request.user)
        services.set_feature("maintenance_mode", enabled, request.user)
        log_action(request.user, "maintenance.set", None, enabled=enabled)
        return self.get(request)


class CacheClearView(APIView):
    permission_classes = P("cache.manage")

    @extend_schema(tags=["Admin: settings"], summary="Invalidate cached settings/toggles (scope=settings) or CMS/dashboard data (scope=content); rate-limit and lockout counters are never cleared", request=Obj("CacheScope"), responses=Obj("Cleared"))
    def post(self, request):
        scope = request.data.get("scope", "all")
        if scope not in ("settings", "content", "all"):
            raise ServiceError("scope must be settings, content or all.", "validation_error", 400)
        n = len(services.clear_caches(scope))
        log_action(request.user, "cache.clear", None, scope=scope)
        return Response({"scope": scope, "keys_cleared": n})


# ------------------------------------------------------------------ webhooks
class WebhooksView(generics.ListCreateAPIView):
    serializer_class = WebhookSerializer
    pagination_class = None

    def get_permissions(self):
        return [IsAuthenticated(), require("webhook.view" if self.request.method == "GET" else "webhook.create")()]

    def get_queryset(self):
        return WebhookEndpoint.objects.all().order_by("-id")

    @extend_schema(tags=["Admin: integrations"], summary="Outbound webhook endpoints (signing secret never listed)")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: integrations"], summary="Register an https endpoint; the signing secret is returned once", request=WebhookSerializer, responses={201: Obj("WebhookCreated")})
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        secret = webhooks.new_secret()
        ep = ser.save(secret=secret, created_by=request.user)
        log_action(request.user, "webhook.create", ep, url=ep.url)
        return Response({**ser.data, "secret": secret, "secret_notice": "Store this secret now; it cannot be shown again."}, status=status.HTTP_201_CREATED)


class WebhookDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require({"GET": "webhook.view", "DELETE": "webhook.delete"}.get(self.request.method, "webhook.update"))()]

    def _get(self, pk):
        ep = WebhookEndpoint.objects.filter(pk=pk).first()
        if not ep:
            raise NotFound("Webhook not found.")
        return ep

    @extend_schema(tags=["Admin: integrations"], responses=WebhookSerializer)
    def get(self, request, pk):
        return Response(WebhookSerializer(self._get(pk)).data)

    @extend_schema(tags=["Admin: integrations"], request=WebhookSerializer, responses=WebhookSerializer)
    def patch(self, request, pk):
        ep = self._get(pk)
        ser = WebhookSerializer(ep, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        log_action(request.user, "webhook.update", ep)
        return Response(ser.data)

    @extend_schema(tags=["Admin: integrations"], responses={204: None})
    def delete(self, request, pk):
        ep = self._get(pk)
        log_action(request.user, "webhook.delete", ep)
        ep.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class WebhookRotateView(APIView):
    permission_classes = P("webhook.update")

    @extend_schema(tags=["Admin: integrations"], summary="Rotate the signing secret (returned once)", request=None, responses=Obj("WebhookSecret"))
    def post(self, request, pk):
        ep = WebhookEndpoint.objects.filter(pk=pk).first()
        if not ep:
            raise NotFound("Webhook not found.")
        ep.secret = webhooks.new_secret()
        ep.save(update_fields=["secret", "updated_at"])
        log_action(request.user, "webhook.rotate", ep)
        return Response({"secret": ep.secret, "secret_notice": "Store this secret now; it cannot be shown again."})


@throttled("admin_sensitive")
class WebhookTestView(APIView):
    permission_classes = P("webhook.update")

    @extend_schema(tags=["Admin: integrations"], summary="Send a signed `webhook.test` event now and report the HTTP status", request=None, responses=Obj("WebhookTest"))
    def post(self, request, pk):
        ep = WebhookEndpoint.objects.filter(pk=pk).first()
        if not ep:
            raise NotFound("Webhook not found.")
        return Response({"result": webhooks.deliver(ep, "webhook.test", {"ping": True})})


# ------------------------------------------------------------------ API keys
class ApiKeysView(generics.ListCreateAPIView):
    serializer_class = ApiKeySerializer
    pagination_class = None

    def get_permissions(self):
        return [IsAuthenticated(), require("webhook.view" if self.request.method == "GET" else "webhook.create")()]

    def get_queryset(self):
        return ApiKey.objects.all().order_by("-id")

    @extend_schema(tags=["Admin: integrations"], summary="API keys (only the prefix is ever shown again)")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    @extend_schema(tags=["Admin: integrations"], summary="Create a key; the full key is returned once", request=ApiKeySerializer, responses={201: Obj("ApiKeyCreated")})
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        raw, prefix, h = apikeys.make_key()
        k = ser.save(prefix=prefix, key_hash=h, created_by=request.user)
        log_action(request.user, "apikey.create", k, scopes=k.scopes)
        return Response({**ser.data, "key": raw, "key_notice": "Store this key now; it cannot be shown again."}, status=status.HTTP_201_CREATED)


class ApiKeyDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("webhook.delete" if self.request.method == "DELETE" else "webhook.update")()]

    def _get(self, pk):
        k = ApiKey.objects.filter(pk=pk).first()
        if not k:
            raise NotFound("API key not found.")
        return k

    @extend_schema(tags=["Admin: integrations"], summary="Enable/disable or rename", request=ApiKeySerializer, responses=ApiKeySerializer)
    def patch(self, request, pk):
        k = self._get(pk)
        ser = ApiKeySerializer(k, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        log_action(request.user, "apikey.update", k, fields=sorted(ser.validated_data))
        return Response(ser.data)

    @extend_schema(tags=["Admin: integrations"], summary="Revoke permanently", responses={204: None})
    def delete(self, request, pk):
        k = self._get(pk)
        log_action(request.user, "apikey.delete", k)
        k.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class IntegrationPingView(APIView):
    authentication_classes = [apikeys.ApiKeyAuthentication]
    permission_classes = [AllowAny]

    @extend_schema(tags=["Integrations"], summary="Verify an API key (X-API-Key header); returns its name and scopes", responses=Obj("KeyInfo"))
    def get(self, request):
        key = request.auth
        if not isinstance(key, ApiKey):
            raise ServiceError("Send an X-API-Key header.", "api_key_required", 401)
        return Response({"name": key.name, "scopes": key.scopes})


# ------------------------------------------------------------------ audit log
def _audit_qs(request):
    p = request.query_params
    qs = AuditLog.objects.all()
    if p.get("actor", "").isdigit():
        qs = qs.filter(actor_id=int(p["actor"]))
    if p.get("action"):
        qs = qs.filter(action__startswith=p["action"])
    if p.get("target_type"):
        qs = qs.filter(target_type=p["target_type"])
    if p.get("target_id"):
        qs = qs.filter(target_id=p["target_id"])
    if p.get("q"):
        qs = qs.filter(Q(actor_email__icontains=p["q"]) | Q(target_repr__icontains=p["q"]) | Q(action__icontains=p["q"]))
    for key, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
        if p.get(key):
            try:
                qs = qs.filter(**{lookup: date.fromisoformat(p[key])})
            except ValueError:
                raise ServiceError(f"'{key}' must be YYYY-MM-DD.", "validation_error", 400)
    return qs


AUDIT_PARAMS = [OpenApiParameter(n, str) for n in ("actor", "action", "target_type", "target_id", "q", "from", "to")]


class AuditLogView(generics.ListAPIView):
    permission_classes = P("audit.view")
    serializer_class = AuditLogSerializer

    @extend_schema(tags=["Admin: audit"], summary="Append-only audit trail (read-only; there is no delete)", parameters=AUDIT_PARAMS)
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        return _audit_qs(self.request)


class AuditLogExportView(APIView):
    permission_classes = P("audit.view")

    @extend_schema(tags=["Admin: audit"], summary="Export the filtered audit trail (csv|xlsx, max 20000 rows)", parameters=AUDIT_PARAMS + [OpenApiParameter("fmt", str)], responses={200: bytes})
    def get(self, request):
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        rows = [[a.created_at.isoformat(timespec="seconds"), a.actor_email, a.action, a.target_type, a.target_id, a.target_repr, a.ip_address or "", a.request_id] for a in _audit_qs(request)[:20000]]
        log_action(request.user, "audit.export", None, rows=len(rows))
        return export_response(fmt, ["Time", "Actor", "Action", "Target type", "Target id", "Target", "IP", "Request"], rows, "audit-log", "Audit log")


# ------------------------------------------------------------------ system health (staff)
class SystemHealthView(APIView):
    permission_classes = [IsAuthenticated, require("report.view")]

    @extend_schema(tags=["Admin: settings"], summary="Dependency status, provider configuration and backlog indicators (no secrets or hostnames)", responses=Obj("SystemHealth"))
    def get(self, request):
        from django.conf import settings

        checks = {}
        try:
            with connection.cursor() as c:
                c.execute("SELECT 1")
            checks["database"] = "up"
        except Exception:
            checks["database"] = "down"
        try:
            cache.set("health:staff", "1", 5)
            checks["cache"] = "up" if cache.get("health:staff") == "1" else "down"
        except Exception:
            checks["cache"] = "down"
        try:
            from config.celery import app as celery_app

            with celery_app.connection_for_write() as conn:
                conn.ensure_connection(max_retries=1, timeout=2)
            checks["celery_broker"] = "up"
        except Exception:
            checks["celery_broker"] = "down"
        try:
            from apps.common.uploads import private_storage

            private_storage().exists("health-probe")
            checks["private_storage"] = "up"
        except Exception:
            checks["private_storage"] = "down"
        providers = {"razorpay": bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET), "razorpay_webhook_secret": bool(settings.RAZORPAY_WEBHOOK_SECRET),
                     "email": "console" not in settings.EMAIL_BACKEND and bool(settings.EMAIL_HOST), "sms": bool(getattr(settings, "SMS_PROVIDER", "")),
                     "push": bool(getattr(settings, "PUSH_PROVIDER", "")), "whatsapp": bool(getattr(settings, "WHATSAPP_PROVIDER", "")), "plagiarism": bool(settings.PLAGIARISM_PROVIDER)}
        from apps.commerce.models import WebhookEvent
        from apps.engagement.models import DeliveryLog

        backlog = {"failed_deliveries": DeliveryLog.objects.filter(status="failed").count(), "failed_payment_webhooks": WebhookEvent.objects.filter(status="failed").count(),
                   "maintenance_mode": services.feature_enabled("maintenance_mode")}
        ok = all(v == "up" for v in (checks["database"],))
        return Response({"status": "ok" if ok and all(v == "up" for v in checks.values()) else "degraded", "checks": checks, "providers_configured": providers, "backlog": backlog,
                         "checked_at": timezone.now().isoformat()})
