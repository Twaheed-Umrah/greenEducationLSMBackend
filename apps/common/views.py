from django.core.cache import cache
from django.db import connection
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


@extend_schema(tags=["system"], responses={200: dict, 503: dict})
class HealthView(APIView):
    """Liveness/readiness: reports only up/down per dependency, never versions, hosts or errors."""

    authentication_classes, permission_classes = [], [AllowAny]

    def get(self, request):
        checks = {}
        try:
            with connection.cursor() as c:
                c.execute("SELECT 1")
            checks["database"] = "up"
        except Exception:
            checks["database"] = "down"
        try:
            cache.set("health", "1", 5)
            checks["cache"] = "up" if cache.get("health") == "1" else "down"
        except Exception:
            checks["cache"] = "down"
        ok = checks["database"] == "up"
        return Response({"status": "ok" if ok else "degraded", "checks": checks}, status=200 if ok else 503)
