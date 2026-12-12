from django.contrib import admin

from .models import ApiKey, FeatureToggle, PlatformSetting, WebhookEndpoint


@admin.register(PlatformSetting)
class PlatformSettingAdmin(admin.ModelAdmin):
    list_display = ("id", "key", "is_secret", "updated_by", "updated_at")
    list_filter = ("is_secret",)
    search_fields = ("key", "description")


@admin.register(FeatureToggle)
class FeatureToggleAdmin(admin.ModelAdmin):
    list_display = ("id", "key", "enabled", "updated_by", "updated_at")
    list_filter = ("enabled",)
    search_fields = ("key",)


@admin.register(WebhookEndpoint)
class WebhookEndpointAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "url", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "url")


@admin.register(ApiKey)
class ApiKeyAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "prefix", "is_active", "last_used_at", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "prefix")
    exclude = ("secret_hash",)
