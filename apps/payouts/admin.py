from django.contrib import admin

from .models import Payout, TeacherEarning


@admin.register(Payout)
class PayoutAdmin(admin.ModelAdmin):
    list_display = ("id", "teacher", "gross_amount", "tds_amount", "net_amount", "status", "requested_at", "paid_at")
    list_filter = ("status",)
    search_fields = ("teacher__email", "teacher__name", "payment_reference")


@admin.register(TeacherEarning)
class TeacherEarningAdmin(admin.ModelAdmin):
    list_display = ("id", "teacher", "course", "sale_amount", "teacher_amount", "status", "available_at")
    list_filter = ("status",)
    search_fields = ("teacher__email", "course__title")
