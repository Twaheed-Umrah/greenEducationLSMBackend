"""All versioned API routes. Each app owns its urls module(s); this file only mounts them under /api/v1/."""
from django.urls import include, path

urlpatterns = [
    path("", include("apps.common.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.accounts.urls_admin")),
    path("", include("apps.rbac.urls")),
    path("", include("apps.site_config.urls")),
    path("", include("apps.catalog.urls")),
    path("", include("apps.enrollments.urls")),
    path("", include("apps.assessments.urls")),
    path("", include("apps.certificates.urls")),
    path("", include("apps.engagement.urls_learner")),
    path("", include("apps.engagement.urls")),
    path("", include("apps.commerce.urls")),
    path("", include("apps.payouts.urls")),
    path("", include("apps.cms.urls")),
    path("", include("apps.reports.urls")),
]
