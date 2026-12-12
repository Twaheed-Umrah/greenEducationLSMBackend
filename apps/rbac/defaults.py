"""Authoritative permission catalogue and built-in roles (seeded idempotently after migrate)."""

# Generic CRUD-style permissions for every administrable resource: <prefix>.view/create/update/delete
RESOURCES = [
    "user", "teacher", "course", "category", "tag", "bundle", "lesson", "enrollment", "order", "payment", "refund", "invoice",
    "coupon", "question", "quiz", "attempt", "assignment", "submission", "grade", "certificate", "certificate_template",
    "live_class", "attendance", "review", "notification", "ticket", "payout", "finance", "cms", "blog", "announcement",
    "broadcast", "report", "audit", "webhook", "badge", "faq", "role",
]
CRUD = ["view", "create", "update", "delete"]

# Special, explicitly named permissions (these are the ones the business rules reference).
SPECIAL = {
    "user.block": "Block a user", "user.unblock": "Unblock a user", "user.deactivate": "Deactivate a user",
    "user.impersonate": "Impersonate a user for support (audited)", "user.force_logout": "Force logout a user",
    "user.reset_password": "Reset a user's password", "user.verify": "Manually verify email/mobile",
    "user.import": "Bulk import users", "user.export": "Bulk export users", "user.bulk_enroll": "Bulk enroll users",
    "role.assign": "Assign roles to users", "permission.assign": "Assign permissions to roles",
    "teacher.approve": "Approve teacher applications", "teacher.reject": "Reject teacher applications",
    "teacher.suspend": "Suspend/reactivate teachers", "teacher.commission": "Set teacher commission",
    "teacher.invite": "Invite teachers", "teacher.documents": "Review teacher documents",
    "course.publish": "Publish courses", "course.approve": "Approve submitted courses", "course.reject": "Reject courses",
    "course.archive": "Archive courses", "course.feature": "Feature / flag courses", "course.moderate": "Moderate course content",
    "enrollment.transfer": "Transfer enrollments", "enrollment.revoke": "Revoke enrollments", "enrollment.extend": "Extend access",
    "enrollment.bulk": "Bulk enroll via CSV",
    "payment.refund": "Initiate refunds", "refund.approve": "Approve refunds", "refund.reject": "Reject refunds",
    "finance.reconcile": "Reconcile payments", "finance.view_sensitive": "View sensitive financial details",
    "coupon.manage": "Manage coupons/offers", "payout.approve": "Approve payouts", "payout.pay": "Mark payouts paid",
    "certificate.issue": "Issue certificates", "certificate.revoke": "Revoke certificates",
    "grade.override": "Override grades", "attempt.reset": "Reset quiz attempts", "question.moderate": "Moderate question bank",
    "report.export": "Export reports", "settings.manage": "Manage platform settings", "settings.secrets": "Manage secret settings",
    "cache.manage": "Manage cache", "audit.view": "View audit logs", "ticket.manage": "Manage support tickets",
    "ticket.assign": "Assign support tickets", "broadcast.send": "Send broadcasts", "content.moderate": "Moderate reported content",
}


def all_permissions() -> dict[str, tuple[str, str]]:
    perms: dict[str, tuple[str, str]] = {}
    for r in RESOURCES:
        for a in CRUD:
            perms[f"{r}.{a}"] = (r, f"{a.capitalize()} {r.replace('_', ' ')}")
    for code, desc in SPECIAL.items():
        perms[code] = (code.split(".")[0], desc)
    return perms


_ALL = set(all_permissions())

_ADMIN_DENY = {
    "role.create", "role.update", "role.delete", "permission.assign", "role.assign", "user.impersonate", "user.delete",
    "settings.secrets", "audit.delete", "cache.manage",
}
_SUB_ADMIN = {
    "user.view", "teacher.view", "teacher.documents", "teacher.approve", "teacher.reject", "course.view", "course.approve",
    "course.reject", "course.moderate", "content.moderate", "review.view", "review.update", "report.view", "ticket.view",
    "ticket.manage", "ticket.assign", "enrollment.view", "certificate.view", "announcement.view", "announcement.create",
    "question.view", "question.moderate", "quiz.view", "assignment.view", "category.view", "category.create", "category.update",
}
_SUPPORT = {
    "announcement.view", "report.view", "ticket.view", "ticket.manage", "ticket.assign", "user.view", "order.view", "enrollment.view",
    "certificate.view",
}

# code -> (display name, description, permission codes). super_admin always holds everything (see rbac.services.user_has_perm).
BUILTIN_ROLES = {
    "super_admin": ("Super Admin", "Full access including role management and secrets", _ALL),
    "admin": ("Admin", "Operational administration without role/secret management", _ALL - _ADMIN_DENY),
    "sub_admin": ("Sub Admin", "Moderation and approvals", _SUB_ADMIN),
    "support": ("Support", "Read-mostly support access", _SUPPORT),
    "teacher": ("Teacher", "Course author (access is object-scoped, not permission-scoped)", set()),
    "student": ("Student", "Learner (access is object-scoped, not permission-scoped)", set()),
}
