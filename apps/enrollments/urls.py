from django.urls import path

from . import views as v
from . import views_admin as a
from . import views_teacher as t

urlpatterns = [
    path("student/dashboard/", v.DashboardView.as_view()),
    path("my-courses/", v.MyCoursesView.as_view()),
    path("my-courses/<int:course_id>/outline/", v.OutlineView.as_view()),
    path("my-courses/<int:course_id>/announcements/", v.CourseAnnouncementsView.as_view()),
    path("my-courses/<int:course_id>/lessons/<int:lesson_id>/", v.LessonContentView.as_view()),
    path("my-courses/<int:course_id>/lessons/<int:lesson_id>/heartbeat/", v.HeartbeatView.as_view()),
    path("my-courses/<int:course_id>/lessons/<int:lesson_id>/complete/", v.LessonCompleteView.as_view()),
    path("teacher/courses/<int:course_id>/students/", t.StudentsView.as_view()),
    path("teacher/courses/<int:course_id>/students/export/", t.StudentsExportView.as_view()),
    path("teacher/courses/<int:course_id>/students/remind/", t.RemindView.as_view()),
    path("teacher/courses/<int:course_id>/students/<int:enrollment_id>/", t.StudentDetailView.as_view()),
    path("teacher/courses/<int:course_id>/students/<int:enrollment_id>/nudge/", t.NudgeView.as_view()),
    path("teacher/courses/<int:course_id>/students/<int:enrollment_id>/remove/", t.RemoveStudentView.as_view()),
    path("admin/enrollments/", a.EnrollmentListCreateView.as_view()),
    path("admin/enrollments/bulk/", a.BulkEnrollView.as_view()),
    path("admin/enrollments/<int:pk>/", a.EnrollmentDetailView.as_view()),
    path("admin/enrollments/<int:pk>/extend/", a.EnrollmentExtendView.as_view()),
    path("admin/enrollments/<int:pk>/revoke/", a.EnrollmentRevokeView.as_view()),
    path("admin/enrollments/<int:pk>/transfer/", a.EnrollmentTransferView.as_view()),
]
