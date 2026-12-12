from django.http import JsonResponse


class MaintenanceModeMiddleware:
    """When maintenance mode is on, public/student/teacher API calls get 503; admin APIs, auth and payment webhooks keep working."""

    # staff tools, authentication (+ /me so the admin UI can load its own profile), payment webhooks and the health probe stay available
    ALLOWED_PREFIXES = ("/api/v1/auth/", "/api/v1/admin/", "/api/v1/webhooks/", "/api/v1/health/", "/api/v1/me/", "/api/schema")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith("/api/") and not request.path.startswith(self.ALLOWED_PREFIXES):
            try:
                from .services import feature_enabled, get_setting

                if feature_enabled("maintenance_mode"):
                    return JsonResponse({"success": False, "error": {"code": "maintenance", "message": get_setting("maintenance_message"), "details": None}}, status=503)
            except Exception:
                pass  # never take the site down because the settings lookup failed
        return self.get_response(request)
