from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from apps.common.admin import auto_register

from .models import (
    AccountDeletionRequest,
    ConsentRecord,
    ImpersonationSession,
    LoginHistory,
    OTPCode,
    Profile,
    TeacherAgreement,
    TeacherDocument,
    TeacherInvitation,
    TeacherProfile,
    TwoFactor,
    User,
    UserSession,
)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ("-id",)
    list_display = ("id", "email", "name", "role", "status", "is_staff", "is_superuser", "is_active", "date_joined")
    list_filter = ("role", "status", "is_staff", "is_active", "is_superuser")
    search_fields = ("email", "name", "mobile")
    readonly_fields = ("last_login", "date_joined", "password_changed_at")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("name", "mobile", "role", "status", "block_reason")}),
        ("Verification", {"fields": ("email_verified_at", "mobile_verified_at")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions", "perm_version")}),
        ("Important dates", {"fields": ("last_login", "date_joined", "password_changed_at", "tokens_valid_after", "last_login_ip")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "name", "role", "status", "password1", "password2", "is_staff", "is_superuser", "is_active"),
            },
        ),
    )


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "country", "state", "language", "timezone")
    search_fields = ("user__email", "user__name")


@admin.register(TeacherProfile)
class TeacherProfileAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "slug", "approval_status", "commission_percent", "experience_years")
    list_filter = ("approval_status",)
    search_fields = ("user__email", "user__name", "slug")


@admin.register(TeacherDocument)
class TeacherDocumentAdmin(admin.ModelAdmin):
    list_display = ("id", "teacher", "kind", "original_name", "status", "created_at")
    list_filter = ("kind", "status")
    search_fields = ("teacher__email", "original_name")


auto_register(
    TeacherAgreement,
    TeacherInvitation,
    OTPCode,
    LoginHistory,
    UserSession,
    TwoFactor,
    ConsentRecord,
    AccountDeletionRequest,
    ImpersonationSession,
)
