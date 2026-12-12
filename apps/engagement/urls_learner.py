from django.urls import path

from . import learner_views as L

urlpatterns = [
    path("learn/notes/", L.NoteListView.as_view()),
    path("learn/notes/export/", L.NoteExportView.as_view()),
    path("learn/notes/<int:pk>/", L.NoteDetailView.as_view()),
    path("learn/bookmarks/", L.BookmarkListView.as_view()),
    path("learn/bookmarks/<int:pk>/", L.BookmarkDetailView.as_view()),
    path("learn/highlights/", L.HighlightListView.as_view()),
    path("learn/highlights/<int:pk>/", L.HighlightDetailView.as_view()),
    path("learn/goal/", L.GoalView.as_view()),
    path("learn/courses/<int:course_id>/discussions/", L.CourseDiscussionsView.as_view()),
    path("learn/courses/<int:course_id>/reports/", L.CourseReportsView.as_view()),
    path("learn/discussions/<int:pk>/", L.DiscussionDetailView.as_view()),
    path("learn/discussions/<int:pk>/replies/", L.ReplyCreateView.as_view()),
    path("learn/discussions/<int:pk>/upvote/", L.DiscussionUpvoteView.as_view()),
    path("learn/discussions/<int:pk>/pin/", L.DiscussionPinView.as_view()),
    path("learn/discussions/<int:pk>/resolve/", L.DiscussionResolveView.as_view()),
    path("learn/discussions/<int:pk>/report/", L.DiscussionReportView.as_view()),
    path("learn/discussions/<int:pk>/hide/", L.DiscussionHideView.as_view()),
    path("learn/discussions/<int:pk>/restore/", L.DiscussionRestoreView.as_view()),
    path("learn/replies/<int:pk>/", L.ReplyDetailView.as_view()),
    path("learn/replies/<int:pk>/upvote/", L.ReplyUpvoteView.as_view()),
    path("learn/replies/<int:pk>/answer/", L.ReplyAnswerView.as_view()),
    path("learn/replies/<int:pk>/report/", L.ReplyReportView.as_view()),
    path("learn/replies/<int:pk>/hide/", L.ReplyHideView.as_view()),
    path("learn/replies/<int:pk>/restore/", L.ReplyRestoreView.as_view()),
    path("learn/reports/<int:pk>/resolve/", L.ReportResolveView.as_view()),
]
