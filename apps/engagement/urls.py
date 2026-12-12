from django.urls import path

from . import views as V
from . import views_admin as A
from . import views_live as L
from . import views_support as S

urlpatterns = [
    # notification centre
    path("notifications/", V.NotificationListView.as_view()),
    path("notifications/unread-count/", V.UnreadCountView.as_view()),
    path("notifications/read-all/", V.NotificationReadAllView.as_view()),
    path("notifications/<int:pk>/read/", V.NotificationReadView.as_view()),
    path("notifications/preferences/", V.PreferencesView.as_view()),
    path("notifications/devices/", V.DeviceListView.as_view()),
    path("notifications/devices/<int:pk>/", V.DeviceDeleteView.as_view()),
    # announcements
    path("announcements/", V.PlatformAnnouncementsView.as_view()),
    path("teacher/courses/<int:course_id>/announcements/", V.TeacherAnnouncementsView.as_view()),
    path("teacher/announcements/<int:pk>/", V.TeacherAnnouncementDetailView.as_view()),
    # messages
    path("messages/", V.ConversationsView.as_view()),
    path("messages/send/", V.SendMessageView.as_view()),
    path("messages/with/<int:user_id>/", V.ThreadView.as_view()),
    # gamification
    path("student/badges/", V.BadgesView.as_view()),
    path("student/points/", V.PointsView.as_view()),
    path("leaderboard/", V.LeaderboardView.as_view()),
    # live classes
    path("teacher/courses/<int:course_id>/live-classes/", L.TeacherLiveClassesView.as_view()),
    path("teacher/live-classes/<int:pk>/", L.TeacherLiveClassDetailView.as_view()),
    path("teacher/live-classes/<int:pk>/attendance/", L.TeacherAttendanceView.as_view()),
    path("teacher/live-classes/<int:pk>/recording/", L.TeacherRecordingView.as_view()),
    path("student/live-classes/", L.StudentLiveClassesView.as_view()),
    path("live-classes/<int:pk>/join/", L.JoinLiveClassView.as_view()),
    path("live-classes/<int:pk>/recording/", L.LiveClassRecordingView.as_view()),
    path("student/calendar/link/", L.CalendarLinkView.as_view()),
    path("calendar/<str:token>.ics", L.CalendarFeedView.as_view()),
    # support
    path("support/tickets/", S.MyTicketsView.as_view()),
    path("support/tickets/<int:pk>/", S.MyTicketDetailView.as_view()),
    path("admin/support/tickets/", S.StaffTicketsView.as_view()),
    path("admin/support/tickets/stats/", S.StaffTicketStatsView.as_view()),
    path("admin/support/tickets/<int:pk>/", S.StaffTicketDetailView.as_view()),
    path("admin/support/tickets/<int:pk>/assign/", S.StaffTicketAssignView.as_view()),
    # admin comms
    path("admin/announcements/", A.AdminAnnouncementsView.as_view()),
    path("admin/announcements/<int:pk>/", A.AdminAnnouncementDetailView.as_view()),
    path("admin/broadcasts/", A.BroadcastListView.as_view()),
    path("admin/broadcasts/preview/", A.BroadcastPreviewView.as_view()),
    path("admin/broadcasts/<int:pk>/", A.BroadcastDetailView.as_view()),
    path("admin/broadcasts/<int:pk>/send/", A.BroadcastSendView.as_view()),
    path("admin/notification-templates/", A.TemplateListView.as_view()),
    path("admin/notification-templates/defaults/", A.TemplateDefaultsView.as_view()),
    path("admin/notification-templates/<int:pk>/", A.TemplateDetailView.as_view()),
    path("admin/badges/", A.AdminBadgesView.as_view()),
    path("admin/badges/<int:pk>/", A.AdminBadgeDetailView.as_view()),
]
