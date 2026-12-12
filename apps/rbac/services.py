"""RBAC: permissions are the union of the user's primary role (User.role) and any extra roles (UserRole). Cached per user and
invalidated by User.perm_version plus a global version counter (bumped whenever any role's permissions change)."""
import logging

from django.core.cache import cache
from django.db import transaction

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError

from .defaults import BUILTIN_ROLES, all_permissions
from .models import Permission, Role, UserRole

logger = logging.getLogger(__name__)
_GLOBAL_KEY = "rbac:gv"
_local_cache: dict = {}  # tiny per-process fallback when Redis is down (keyed by version so it can never be stale)
STAFF = ("super_admin", "admin", "sub_admin", "support")


def _global_version() -> int:
    try:
        v = cache.get(_GLOBAL_KEY)
        if v is None:
            cache.set(_GLOBAL_KEY, 1, None)
            v = 1
        return v
    except Exception:
        return 0


def bump_global_version():
    try:
        cache.incr(_GLOBAL_KEY)
    except Exception:
        try:
            cache.set(_GLOBAL_KEY, 2, None)
        except Exception:
            logger.warning("rbac cache unavailable", exc_info=True)
    _local_cache.clear()


def permission_codes(user) -> set[str]:
    key = f"rbac:u{user.pk}:{user.perm_version}:{_global_version()}"
    try:
        hit = cache.get(key)
        if hit is not None:
            return set(hit)
    except Exception:
        if key in _local_cache:
            return set(_local_cache[key])
    codes = set(Permission.objects.filter(roles__code=user.role).values_list("code", flat=True))
    codes |= set(Permission.objects.filter(roles__user_links__user=user).values_list("code", flat=True))
    try:
        cache.set(key, list(codes), 300)
    except Exception:
        _local_cache[key] = list(codes)
    return codes


def user_has_perm(user, code: str) -> bool:
    if not user or not getattr(user, "is_authenticated", False) or user.status != "active":
        return False
    if user.role == "super_admin":
        return True
    return code in permission_codes(user)


def seed_defaults():
    """Idempotent. Creates missing permissions and built-in roles. For an existing system role only permissions that are NEW in this
    release are granted by default, so a grant an admin deliberately removed is never resurrected on later migrations."""
    perms, new_codes = {}, set()
    for code, (resource, desc) in all_permissions().items():
        p, created = Permission.objects.update_or_create(code=code, defaults={"resource": resource, "description": desc})
        perms[code] = p
        if created:
            new_codes.add(code)
    for code, (name, desc, grants) in BUILTIN_ROLES.items():
        role, created = Role.objects.get_or_create(code=code, defaults={"name": name, "description": desc, "is_system": True})
        wanted = [perms[c] for c in grants if c in perms and (created or c in new_codes)]
        if wanted:
            role.permissions.add(*wanted)
    bump_global_version()


# ------------------------------------------------------------------ management (with privilege-escalation guards)
def _can_grant(actor, codes: set[str]):
    if actor.role == "super_admin":
        return
    missing = [c for c in codes if not user_has_perm(actor, c)]
    if missing:
        raise Forbidden("You cannot grant permissions you do not hold yourself.", "privilege_escalation", details={"permissions": sorted(missing)})


@transaction.atomic
def create_role(actor, code: str, name: str, description: str, permission_codes_: list[str]) -> Role:
    if Role.objects.filter(code=code).exists():
        raise Conflict("A role with this code already exists.", "role_exists")
    perms = _resolve(permission_codes_)
    _can_grant(actor, set(permission_codes_))
    role = Role.objects.create(code=code, name=name, description=description)
    role.permissions.set(perms)
    bump_global_version()
    log_action(actor, "role.create", role, permissions=sorted(permission_codes_))
    return role


def _resolve(codes):
    perms = list(Permission.objects.filter(code__in=codes))
    if len(perms) != len(set(codes)):
        raise ServiceError("Unknown permission code(s).", "unknown_permission")
    return perms


@transaction.atomic
def update_role(actor, role: Role, *, name=None, description=None, permission_codes_=None) -> Role:
    if role.code == "super_admin":
        raise Forbidden("The super admin role cannot be modified.", "system_role")
    if role.is_system and name is not None and name != role.name:
        raise Forbidden("System roles cannot be renamed.", "system_role")
    if permission_codes_ is not None:
        before = set(role.permissions.values_list("code", flat=True))
        added = set(permission_codes_) - before
        _can_grant(actor, added)
        role.permissions.set(_resolve(permission_codes_))
        log_action(actor, "role.permissions_changed", role, added=sorted(added), removed=sorted(before - set(permission_codes_)))
    if name is not None:
        role.name = name
    if description is not None:
        role.description = description
    role.save()
    bump_global_version()
    return role


@transaction.atomic
def delete_role(actor, role: Role):
    if role.is_system:
        raise Forbidden("System roles cannot be deleted.", "system_role")
    if role.user_links.exists():
        raise Conflict("Remove this role from its users first.", "role_in_use")
    log_action(actor, "role.delete", role)
    role.delete()
    bump_global_version()


@transaction.atomic
def set_user_roles(actor, user, role_codes: list[str]):
    roles = list(Role.objects.filter(code__in=role_codes))
    if len(roles) != len(set(role_codes)):
        raise ServiceError("Unknown role.", "unknown_role")
    if user.pk == actor.pk:
        raise Forbidden("You cannot change your own roles.", "self_assignment")
    if user.role == "super_admin" and actor.role != "super_admin":
        raise Forbidden("Only a super admin can change a super admin.", "privilege_escalation")
    for r in roles:
        _can_grant(actor, set(r.permissions.values_list("code", flat=True)))
    UserRole.objects.filter(user=user).exclude(role__in=roles).delete()
    for r in roles:
        UserRole.objects.get_or_create(user=user, role=r, defaults={"assigned_by": actor})
    user.__class__.objects.filter(pk=user.pk).update(perm_version=user.perm_version + 1)
    log_action(actor, "role.assign", user, roles=sorted(role_codes))


@transaction.atomic
def set_primary_role(actor, user, role: str):
    if role not in BUILTIN_ROLES:
        raise ServiceError("Unknown role.", "unknown_role")
    if user.pk == actor.pk:
        raise Forbidden("You cannot change your own role.", "self_assignment")
    if actor.role != "super_admin" and (role in ("super_admin", "admin") or user.role in ("super_admin", "admin")):
        raise Forbidden("Only a super admin can grant or change admin roles.", "privilege_escalation")
    if user.role == "super_admin" and role != "super_admin":
        from apps.accounts.models import User

        if User.objects.filter(role="super_admin", status="active").exclude(pk=user.pk).count() == 0:
            raise Conflict("At least one active super admin must remain.", "last_super_admin")
    old = user.role
    user.role, user.is_staff = role, role in STAFF
    user.perm_version += 1
    user.save(update_fields=["role", "is_staff", "perm_version"])
    from apps.accounts import services as acc

    acc.revoke_all_sessions(user, reason="role_changed")
    log_action(actor, "role.primary_changed", user, old=old, new=role)
