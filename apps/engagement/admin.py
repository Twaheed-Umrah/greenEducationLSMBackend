from django.contrib import admin

from apps.common.admin import auto_register

from .models import (
    Announcement,
    Attendance,
    Badge,
    Bookmark,
    Broadcast,
    ContentReport,
    DeliveryLog,
    DeviceToken,
    Discussion,
    Highlight,
    LearnerGoal,
    LiveClass,
    Message,
    Note,
    Notification,
    NotificationTemplate,
    PointsLedger,
    Reply,
    StreakState,
    SupportTicket,
    TicketAttachment,
    TicketReply,
    Upvote,
    UserBadge,
)


@admin.register(LiveClass)
class LiveClassAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "course", "created_by", "provider", "start_at", "is_cancelled")
    list_filter = ("provider", "is_cancelled")
    search_fields = ("title", "course__title")


@admin.register(SupportTicket)
class SupportTicketAdmin(admin.ModelAdmin):
    list_display = ("id", "number", "subject", "category", "user", "status", "priority", "assigned_to", "created_at")
    list_filter = ("status", "priority", "category")
    search_fields = ("subject", "user__email")


auto_register(
    NotificationTemplate,
    Notification,
    DeliveryLog,
    DeviceToken,
    Broadcast,
    Note,
    Bookmark,
    Highlight,
    LearnerGoal,
    Discussion,
    Reply,
    Upvote,
    ContentReport,
    Announcement,
    Message,
    Attendance,
    TicketReply,
    TicketAttachment,
    Badge,
    UserBadge,
    PointsLedger,
    StreakState,
)
