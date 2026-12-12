from django.urls import path

from . import views as V

urlpatterns = [
    path("admin/settings/", V.SettingsView.as_view()),
    path("admin/features/", V.FeaturesView.as_view()),
    path("admin/maintenance/", V.MaintenanceView.as_view()),
    path("admin/cache/clear/", V.CacheClearView.as_view()),
    path("admin/webhooks/", V.WebhooksView.as_view()),
    path("admin/webhooks/<int:pk>/", V.WebhookDetailView.as_view()),
    path("admin/webhooks/<int:pk>/rotate-secret/", V.WebhookRotateView.as_view()),
    path("admin/webhooks/<int:pk>/test/", V.WebhookTestView.as_view()),
    path("admin/api-keys/", V.ApiKeysView.as_view()),
    path("admin/api-keys/<int:pk>/", V.ApiKeyDetailView.as_view()),
    path("integrations/ping/", V.IntegrationPingView.as_view()),
    path("admin/audit-logs/", V.AuditLogView.as_view()),
    path("admin/audit-logs/export/", V.AuditLogExportView.as_view()),
    path("admin/system-health/", V.SystemHealthView.as_view()),
]
