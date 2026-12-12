from django.contrib import admin

from .models import Certificate, CertificateTemplate


@admin.register(CertificateTemplate)
class CertificateTemplateAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "is_default", "created_at")
    list_filter = ("is_default",)
    search_fields = ("name",)


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ("id", "number", "user", "course", "status", "issued_at")
    list_filter = ("status",)
    search_fields = ("number", "user__email", "holder_name", "course__title")
