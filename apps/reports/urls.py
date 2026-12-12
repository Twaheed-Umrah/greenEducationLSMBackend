from django.urls import path

from . import views as V

urlpatterns = [
    path("admin/dashboard/", V.AdminDashboardView.as_view()),
    path("admin/reports/", V.AdminReportListView.as_view()),
    path("admin/reports/scheduled/", V.ScheduledListView.as_view()),
    path("admin/reports/scheduled/<int:pk>/", V.ScheduledDetailView.as_view()),
    path("admin/reports/exports/", V.AdminExportListView.as_view()),
    path("admin/reports/exports/<int:pk>/", V.AdminExportDetailView.as_view()),
    path("admin/reports/<slug:key>/", V.AdminReportRunView.as_view()),
    path("admin/reports/<slug:key>/export/", V.AdminExportView.as_view()),
    path("teacher/dashboard/", V.TeacherDashboardView.as_view()),
    path("teacher/reports/", V.TeacherReportListView.as_view()),
    path("teacher/reports/exports/", V.TeacherExportListView.as_view()),
    path("teacher/reports/exports/<int:pk>/", V.TeacherExportDetailView.as_view()),
    path("teacher/reports/<slug:key>/", V.TeacherReportRunView.as_view()),
    path("teacher/reports/<slug:key>/export/", V.TeacherExportView.as_view()),
]
