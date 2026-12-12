from django.urls import path

from . import views as v

urlpatterns = [
    path("admin/permissions/", v.PermissionListView.as_view()),
    path("admin/roles/", v.RoleListCreateView.as_view()),
    path("admin/roles/<int:pk>/", v.RoleDetailView.as_view()),
    path("admin/users/<int:pk>/roles/", v.UserRolesView.as_view()),
    path("admin/users/<int:pk>/primary-role/", v.UserPrimaryRoleView.as_view()),
]
