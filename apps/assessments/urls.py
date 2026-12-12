from django.urls import path

from . import views_admin as A
from . import views_student as S
from . import views_teacher as T

urlpatterns = [
    # learner: quizzes
    path("quizzes/", S.QuizListView.as_view()),
    path("quizzes/<int:pk>/", S.QuizDetailView.as_view()),
    path("quizzes/<int:pk>/attempts/", S.QuizAttemptsView.as_view()),
    path("quizzes/<int:pk>/compare/", S.QuizCompareView.as_view()),
    path("attempts/<int:pk>/", S.AttemptDetailView.as_view()),
    path("attempts/<int:pk>/answers/<int:position>/", S.AttemptAnswerView.as_view()),
    path("attempts/<int:pk>/palette/", S.AttemptPaletteView.as_view()),
    path("attempts/<int:pk>/events/", S.AttemptEventView.as_view()),
    path("attempts/<int:pk>/submit/", S.AttemptSubmitView.as_view()),
    path("attempts/<int:pk>/result/", S.AttemptResultView.as_view()),
    # learner: assignments
    path("assignments/", S.AssignmentListView.as_view()),
    path("assignments/<int:pk>/", S.AssignmentDetailView.as_view()),
    path("assignments/<int:pk>/submissions/", S.AssignmentSubmissionsView.as_view()),
    path("assignments/<int:pk>/submissions/<int:submission_id>/", S.SubmissionEditView.as_view()),
    path("submissions/<int:submission_id>/comments/", S.SubmissionCommentsView.as_view()),
    # teacher: question bank
    path("teacher/questions/", T.TeacherQuestionListCreateView.as_view()),
    path("teacher/questions/import/", T.TeacherQuestionImportView.as_view()),
    path("teacher/questions/export/", T.TeacherQuestionExportView.as_view()),
    path("teacher/questions/template/", T.TeacherQuestionTemplateView.as_view()),
    path("teacher/questions/<int:pk>/", T.TeacherQuestionDetailView.as_view()),
    path("teacher/questions/<int:pk>/duplicate/", T.TeacherQuestionDuplicateView.as_view()),
    path("teacher/questions/<int:pk>/media/", T.TeacherQuestionMediaView.as_view()),
    # teacher: quizzes
    path("teacher/courses/<int:course_id>/quizzes/", T.TeacherCourseQuizListCreateView.as_view()),
    path("teacher/quizzes/<int:pk>/", T.TeacherQuizDetailView.as_view()),
    path("teacher/quizzes/<int:pk>/questions/", T.TeacherQuizQuestionsView.as_view()),
    path("teacher/quizzes/<int:pk>/rules/", T.TeacherQuizRulesView.as_view()),
    path("teacher/quizzes/<int:pk>/actions/<str:action>/", T.TeacherQuizActionView.as_view()),
    path("teacher/quizzes/<int:pk>/analytics/", T.TeacherQuizAnalyticsView.as_view()),
    path("teacher/quizzes/<int:pk>/attempts/", T.TeacherQuizAttemptsView.as_view()),
    path("teacher/quizzes/<int:pk>/attempts/export/", T.TeacherQuizAttemptsExportView.as_view()),
    path("teacher/grading-queue/", T.TeacherGradingQueueView.as_view()),
    path("teacher/attempts/<int:pk>/", T.TeacherAttemptDetailView.as_view()),
    path("teacher/attempts/<int:pk>/grade/", T.TeacherAttemptGradeView.as_view()),
    path("teacher/attempts/<int:pk>/reset/", T.TeacherAttemptResetView.as_view()),
    # teacher: assignments
    path("teacher/courses/<int:course_id>/assignments/", T.TeacherCourseAssignmentListCreateView.as_view()),
    path("teacher/assignments/<int:pk>/", T.TeacherAssignmentDetailView.as_view()),
    path("teacher/assignments/<int:pk>/actions/<str:action>/", T.TeacherAssignmentActionView.as_view()),
    path("teacher/assignments/<int:pk>/attachments/", T.TeacherAssignmentAttachmentView.as_view()),
    path("teacher/assignments/<int:pk>/attachments/<int:attachment_id>/", T.TeacherAssignmentAttachmentDeleteView.as_view()),
    path("teacher/assignments/<int:pk>/rubric/", T.TeacherAssignmentRubricView.as_view()),
    path("teacher/assignments/<int:pk>/submissions/", T.TeacherAssignmentSubmissionsView.as_view()),
    path("teacher/assignments/<int:pk>/bulk-grade/", T.TeacherAssignmentBulkGradeView.as_view()),
    path("teacher/assignments/<int:pk>/extensions/", T.TeacherAssignmentExtensionsView.as_view()),
    path("teacher/assignments/<int:pk>/download-zip/", T.TeacherAssignmentZipView.as_view()),
    path("teacher/assignments/<int:pk>/grades-export/", T.TeacherAssignmentGradesExportView.as_view()),
    path("teacher/submissions/<int:pk>/", T.TeacherSubmissionDetailView.as_view()),
    path("teacher/submissions/<int:pk>/grade/", T.TeacherSubmissionGradeView.as_view()),
    path("teacher/submissions/<int:pk>/resubmission/", T.TeacherSubmissionResubmitView.as_view()),
    path("teacher/submissions/<int:pk>/comments/", T.TeacherSubmissionCommentsView.as_view()),
    path("teacher/submissions/<int:pk>/plagiarism/", T.TeacherSubmissionPlagiarismView.as_view()),
    # admin oversight
    path("admin/questions/", A.AdminQuestionListView.as_view()),
    path("admin/questions/<int:pk>/moderate/", A.AdminQuestionModerateView.as_view()),
    path("admin/quizzes/", A.AdminQuizListView.as_view()),
    path("admin/assignments/", A.AdminAssignmentListView.as_view()),
    path("admin/attempts/", A.AdminAttemptListView.as_view()),
    path("admin/attempts/<int:pk>/", A.AdminAttemptDetailView.as_view()),
    path("admin/attempts/<int:pk>/reset/", A.AdminAttemptResetView.as_view()),
    path("admin/attempts/<int:pk>/grade/", A.AdminAttemptGradeOverrideView.as_view()),
    path("admin/submissions/", A.AdminSubmissionListView.as_view()),
    path("admin/submissions/<int:pk>/grade/", A.AdminSubmissionGradeOverrideView.as_view()),
]
