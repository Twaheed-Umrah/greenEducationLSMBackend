from django.urls import path

from . import views as V

urlpatterns = [
    path("teacher/earnings/summary/", V.EarningSummaryView.as_view()),
    path("teacher/earnings/export/", V.EarningExportView.as_view()),
    path("teacher/earnings/", V.EarningListView.as_view()),
    path("teacher/payouts/", V.TeacherPayoutsView.as_view()),
    path("teacher/payouts/<int:pk>/", V.TeacherPayoutDetailView.as_view()),
    path("teacher/payouts/<int:pk>/export/", V.TeacherPayoutStatementExportView.as_view()),
    path("admin/payouts/", V.AdminPayoutsView.as_view()),
    path("admin/payouts/<int:pk>/", V.AdminPayoutDetailView.as_view()),
    path("admin/payouts/<int:pk>/approve/", V.AdminPayoutApproveView.as_view()),
    path("admin/payouts/<int:pk>/reject/", V.AdminPayoutRejectView.as_view()),
    path("admin/payouts/<int:pk>/paid/", V.AdminPayoutPaidView.as_view()),
    path("admin/payouts/<int:pk>/failed/", V.AdminPayoutFailedView.as_view()),
    path("admin/finance/summary/", V.AdminFinanceSummaryView.as_view()),
]
