from django.contrib import admin
from django.db import models

from .models import AuditLog, ExportJob, FileAccessLog


def auto_register(*model_classes):
    """Register models with sensible default list_display columns if not already registered."""
    for model in model_classes:
        if admin.site.is_registered(model):
            continue
        cols = [
            f.name
            for f in model._meta.concrete_fields
            if not isinstance(f, (models.TextField, models.JSONField, models.BinaryField))
        ][:8]
        attrs = {"list_display": tuple(cols) or ("__str__",)}
        admin_cls = type(f"{model.__name__}AutoAdmin", (admin.ModelAdmin,), attrs)
        admin.site.register(model, admin_cls)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "action", "actor_email", "target_type", "target_id", "ip_address")
    list_filter = ("action", "target_type")
    search_fields = ("actor_email", "action", "target_type", "target_id")
    readonly_fields = [f.name for f in AuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExportJob)
class ExportJobAdmin(admin.ModelAdmin):
    list_display = ("id", "kind", "status", "requested_by", "row_count", "created_at")
    list_filter = ("kind", "status")
    search_fields = ("kind", "requested_by__email")


@admin.register(FileAccessLog)
class FileAccessLogAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "kind", "object_id", "user", "path", "ip_address")
    list_filter = ("kind",)
    search_fields = ("path", "user__email")
