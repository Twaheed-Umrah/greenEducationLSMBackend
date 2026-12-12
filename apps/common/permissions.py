from django.conf import settings
from rest_framework.permissions import BasePermission

STAFF_ROLES = ("super_admin", "admin", "sub_admin", "support")


def has_role(user, *roles) -> bool:
    return bool(user and user.is_authenticated and user.role in roles)


class _Role(BasePermission):
    roles: tuple = ()

    def has_permission(self, request, view):
        return has_role(request.user, *self.roles)


class IsStudent(_Role):
    roles = ("student",)


class IsTeacher(_Role):
    roles = ("teacher",)


class IsStaffRole(_Role):
    roles = STAFF_ROLES


class IsSuperAdmin(_Role):
    roles = ("super_admin",)


class IsApprovedTeacher(BasePermission):
    message = "Your teacher account is not approved yet."

    def has_permission(self, request, view):
        u = request.user
        if not has_role(u, "teacher"):
            return False
        tp = getattr(u, "teacher_profile", None)
        return bool(tp and tp.approval_status == "approved" and u.status == "active")


def _mfa_ok(request) -> bool:
    u = request.user
    if u.role not in settings.MFA_REQUIRED_ROLES:
        return True
    return bool(request.auth is not None and getattr(request.auth, "get", lambda *_: None)("mfa"))


def require(*codes, any_of=False):
    """Returns a DRF permission class granting access when the user holds the RBAC permission code(s)."""

    class Has(BasePermission):
        message = "You do not have permission to perform this action."

        def has_permission(self, request, view):
            from apps.rbac.services import user_has_perm

            u = request.user
            if not (u and u.is_authenticated and u.status == "active"):
                return False
            ok = [user_has_perm(u, c) for c in codes]
            if not (any(ok) if any_of else all(ok)):
                return False
            if not _mfa_ok(request):
                self.message = "Multi-factor authentication is required for this role."
                return False
            return True

    Has.__name__ = "Has_" + "_".join(c.replace(".", "_") for c in codes)
    return Has
