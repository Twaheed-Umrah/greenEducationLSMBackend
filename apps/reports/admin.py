from django.contrib import admin

from .models import ScheduledReport


@admin.register(ScheduledReport)
class ScheduledReportAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "report", "frequency", "fmt", "is_active", "next_run_at")
    list_filter = ("frequency", "fmt", "is_active")
    search_fields = ("name", "report")
