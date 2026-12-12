from django.urls import path

from . import views_admin as V

urlpatterns = [
    path("auth/impersonation/end/", V.ImpersonationEndView.as_view()),
    path("admin/users/", V.UsersView.as_view()),
    path("admin/users/export/", V.UserExportView.as_view()),
    path("admin/users/import/", V.UserImportView.as_view()),
    path("admin/users/deletion-requests/", V.DeletionQueueView.as_view()),
    path("admin/users/deletion-requests/<int:pk>/process/", V.DeletionProcessView.as_view()),
    path("admin/users/deletion-requests/<int:pk>/cancel/", V.DeletionCancelView.as_view()),
    path("admin/users/impersonations/", V.ImpersonationLogView.as_view()),
    path("admin/users/<int:pk>/", V.UserDetailView.as_view()),
    path("admin/users/<int:pk>/block/", V.BlockView.as_view()),
    path("admin/users/<int:pk>/unblock/", V.UnblockView.as_view()),
    path("admin/users/<int:pk>/deactivate/", V.DeactivateView.as_view()),
    path("admin/users/<int:pk>/force-logout/", V.ForceLogoutView.as_view()),
    path("admin/users/<int:pk>/reset-password/", V.ResetPasswordView.as_view()),
    path("admin/users/<int:pk>/verify/", V.VerifyContactView.as_view()),
    path("admin/users/<int:pk>/impersonate/", V.ImpersonateView.as_view()),
    path("admin/users/<int:pk>/activity/", V.UserActivityView.as_view()),
    path("admin/users/<int:pk>/orders/", V.UserOrdersView.as_view()),
    path("admin/teachers/", V.TeachersView.as_view()),
    path("admin/teachers/invitations/", V.InvitationsView.as_view()),
    path("admin/teachers/invitations/<int:pk>/revoke/", V.InvitationRevokeView.as_view()),
    path("admin/teachers/documents/<int:doc_id>/review/", V.DocumentReviewView.as_view()),
    path("admin/teachers/<int:pk>/", V.TeacherDetailView.as_view()),
    path("admin/teachers/<int:pk>/approve/", V.TeacherApproveView.as_view()),
    path("admin/teachers/<int:pk>/reject/", V.TeacherRejectView.as_view()),
    path("admin/teachers/<int:pk>/suspend/", V.TeacherSuspendView.as_view()),
    path("admin/teachers/<int:pk>/reactivate/", V.TeacherReactivateView.as_view()),
    path("admin/teachers/<int:pk>/commission/", V.TeacherCommissionView.as_view()),
]
