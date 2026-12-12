from django.contrib import admin

from apps.common.admin import auto_register

from .models import Enrollment, EnrollmentEvent, LearningActivity, LessonProgress


@admin.register(Enrollment)
class EnrollmentAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "course", "status", "source", "progress_percent", "expires_at", "created_at")
    list_filter = ("status", "source")
    search_fields = ("user__email", "user__name", "course__title")


auto_register(EnrollmentEvent, LessonProgress, LearningActivity)
