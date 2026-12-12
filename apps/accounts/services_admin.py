"""Administrative user and teacher management. Every action: hierarchy-checked, reasoned where destructive, audited, and session-revoking where needed."""
import csv
import io
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.common.sanitize import clean_text

from . import services
from .models import AccountDeletionRequest, Profile, TeacherDocument, TeacherInvitation, TeacherProfile, User

RANK = {"student": 0, "teacher": 0, "support": 1, "sub_admin": 2, "admin": 3, "super_admin": 4}
CREATABLE_BY = {"super_admin": {"student", "teacher", "support", "sub_admin", "admin"}, "admin": {"student", "teacher", "support", "sub_admin"}}
MAX_IMPORT_ROWS = 1000


def get_user(pk) -> User:
    u = User.objects.filter(pk=pk).exclude(status="deleted").first()
    if not u:
        raise NotFound("User not found.")
    return u


def assert_can_manage(actor: User, target: User, *, allow_self=False):
    """Nobody can act on themselves for destructive actions, and nobody can act on an account of equal or higher rank."""
    if target.pk == actor.pk:
        if allow_self:
            return
        raise Forbidden("You cannot perform this action on your own account.", "not_allowed")
    if RANK.get(target.role, 0) >= RANK.get(actor.role, 0) and RANK.get(target.role, 0) > 0:
        raise Forbidden("You cannot manage an account of equal or higher rank.", "not_allowed")


def _reason(reason, required=True) -> str:
    r = clean_text(reason or "")[:300]
    if required and not r:
        raise ServiceError("A reason is required.", "reason_required", 400)
    return r


# ------------------------------------------------------------------ create / edit
def create_user(actor: User, *, name, email, role="student", mobile="") -> User:
    if role not in CREATABLE_BY.get(actor.role, set()):
        raise Forbidden("You cannot create an account with that role.", "role_not_allowed")
    email = services.norm_email(email)
    mobile = services.norm_mobile(mobile) if mobile else ""
    if User.objects.filter(email__iexact=email).exists():
        raise Conflict("A user with this email already exists.", "email_in_use")
    if mobile and User.objects.filter(mobile=mobile).exists():
        raise Conflict("A user with this mobile already exists.", "mobile_in_use")
    try:
        with transaction.atomic():
            u = User(email=email, name=clean_text(name)[:150], mobile=mobile, role=role, email_verified_at=timezone.now(), is_staff=role in ("support", "sub_admin", "admin", "super_admin"))
            u.set_unusable_password()                     # no password is ever chosen or emailed: the person sets it via the OTP password-reset flow
            u.save()
            Profile.objects.get_or_create(user=u)
            if role == "teacher":
                TeacherProfile.objects.create(user=u, slug=services._unique_teacher_slug(u.name), approval_status="approved", approved_at=timezone.now(), approved_by=actor)
            if role in ("support", "sub_admin", "admin"):
                from apps.rbac.services import set_user_roles

                set_user_roles(actor, u, [role])
            log_action(actor, "user.create", u, role=role)
    except IntegrityError:
        raise Conflict("A user with these details already exists.", "duplicate_user")
    try:
        services.request_password_reset(email)
    except Exception:                                      # the admin can re-trigger it; creation must not fail on mail problems
        pass
    return u


def update_user(actor: User, target: User, data: dict) -> User:
    assert_can_manage(actor, target, allow_self=True)
    changed = []
    if "name" in data:
        target.name = clean_text(data["name"])[:150]
        changed.append("name")
    if "mobile" in data:
        m = services.norm_mobile(data["mobile"]) if data["mobile"] else ""
        if m and User.objects.filter(mobile=m).exclude(pk=target.pk).exists():
            raise Conflict("A user with this mobile already exists.", "mobile_in_use")
        target.mobile, target.mobile_verified_at = m, None
        changed.append("mobile")
    if "email" in data:
        e = services.norm_email(data["email"])
        if User.objects.filter(email__iexact=e).exclude(pk=target.pk).exists():
            raise Conflict("A user with this email already exists.", "email_in_use")
        if e != target.email:
            target.email, target.email_verified_at = e, None
            changed.append("email")
    if changed:
        target.save()
        if "email" in changed:
            services.revoke_all_sessions(target, reason="email_changed_by_admin")
        log_action(actor, "user.update", target, fields=changed)
    return target


# ------------------------------------------------------------------ status
def block_user(actor, target, reason):
    assert_can_manage(actor, target)
    reason = _reason(reason)
    target.status, target.block_reason, target.tokens_valid_after = "blocked", reason, timezone.now()
    target.save(update_fields=["status", "block_reason", "tokens_valid_after"])
    services.revoke_all_sessions(target, reason="blocked")
    log_action(actor, "user.block", target, reason=reason)
    return target


def deactivate_user(actor, target, reason):
    assert_can_manage(actor, target)
    reason = _reason(reason)
    if target.status in ("deleted", "pending_deletion"):
        raise Conflict("This account is being deleted.", "invalid_state")
    target.status, target.block_reason, target.tokens_valid_after = "deactivated", reason, timezone.now()
    target.save(update_fields=["status", "block_reason", "tokens_valid_after"])
    services.revoke_all_sessions(target, reason="deactivated")
    log_action(actor, "user.deactivate", target, reason=reason)
    return target


def unblock_user(actor, target):
    assert_can_manage(actor, target)
    if target.status not in ("blocked", "deactivated"):
        raise Conflict("This account is not blocked or deactivated.", "invalid_state")
    target.status, target.block_reason = "active", ""
    target.save(update_fields=["status", "block_reason"])
    log_action(actor, "user.unblock", target)
    return target


def force_logout(actor, target):
    assert_can_manage(actor, target, allow_self=True)
    target.tokens_valid_after = timezone.now()
    target.save(update_fields=["tokens_valid_after"])
    services.revoke_all_sessions(target, reason="forced_logout")
    log_action(actor, "user.force_logout", target)


def trigger_password_reset(actor, target):
    assert_can_manage(actor, target)
    if target.status != "active":
        raise Conflict("Only active accounts can be sent a reset code.", "invalid_state")
    services.request_password_reset(target.email)          # code goes to the account owner only; staff never see it
    services.revoke_all_sessions(target, reason="password_reset_by_admin")
    log_action(actor, "user.password_reset", target)


def verify_contact(actor, target, which):
    assert_can_manage(actor, target, allow_self=True)
    now = timezone.now()
    if which == "email":
        target.email_verified_at = target.email_verified_at or now
    elif which == "mobile":
        if not target.mobile:
            raise ServiceError("The user has no mobile number.", "no_mobile", 400)
        target.mobile_verified_at = target.mobile_verified_at or now
    else:
        raise ServiceError("which must be email or mobile.", "validation_error", 400)
    target.save(update_fields=["email_verified_at", "mobile_verified_at"])
    log_action(actor, "user.verify", target, which=which)


def delete_user(actor, target, reason):
    assert_can_manage(actor, target)
    reason = _reason(reason)
    if target.role in ("super_admin", "admin"):
        raise Forbidden("Administrator accounts cannot be deleted here.", "not_allowed")
    log_action(actor, "user.delete", target, reason=reason)
    services.anonymise_user(target)                          # orders, certificates and audit records stay referentially intact


def impersonate(actor, target, reason, meta):
    assert_can_manage(actor, target)
    if target.status != "active":
        raise Conflict("Only active accounts can be impersonated.", "invalid_state")
    return services.start_impersonation(actor, target, reason, meta)


# ------------------------------------------------------------------ teachers
def _teacher(pk) -> tuple[User, TeacherProfile]:
    u = User.objects.filter(pk=pk, role="teacher").exclude(status="deleted").first()
    tp = TeacherProfile.objects.filter(user=u).first() if u else None
    if not tp:
        raise NotFound("Teacher not found.")
    return u, tp


def decide_teacher(actor, pk, decision, note=""):
    from apps.engagement.notifications import notify

    u, tp = _teacher(pk)
    note = _reason(note, required=decision in ("reject", "suspend"))
    allowed = {"approve": ("pending", "rejected"), "reject": ("pending",), "suspend": ("approved",), "reactivate": ("suspended",)}
    if decision not in allowed:
        raise ServiceError("Unknown decision.", "validation_error", 400)
    with transaction.atomic():
        tp = TeacherProfile.objects.select_for_update().get(pk=tp.pk)
        if tp.approval_status not in allowed[decision]:
            raise Conflict(f"A {tp.approval_status} teacher cannot be {decision}d.", "invalid_transition")
        if decision == "approve":
            tp.approval_status, tp.approved_at, tp.approved_by = "approved", timezone.now(), actor
        else:
            tp.approval_status = {"reject": "rejected", "suspend": "suspended", "reactivate": "approved"}[decision]
        tp.approval_note = note
        tp.save()
        log_action(actor, f"teacher.{decision}", u, note=note)
    if decision == "suspend":
        services.revoke_all_sessions(u, reason="teacher_suspended")
    word = {"approve": "approved", "reject": "rejected", "suspend": "suspended", "reactivate": "reactivated"}[decision]
    notify(u, "teacher_decision", {"decision": word, "comments": note}, dedupe_key=f"teacher:{u.pk}:{word}:{int(timezone.now().timestamp())}")
    return tp


def set_commission(actor, pk, percent):
    from decimal import Decimal, InvalidOperation

    u, tp = _teacher(pk)
    if percent in (None, ""):
        value = None
    else:
        try:
            value = Decimal(str(percent)).quantize(Decimal("0.01"))
        except InvalidOperation:
            raise ServiceError("Commission must be a number.", "validation_error", 400)
        if not Decimal(0) <= value <= Decimal(100):
            raise ServiceError("Commission must be between 0 and 100.", "validation_error", 400)
    before = tp.commission_percent
    tp.commission_percent = value
    tp.save(update_fields=["commission_percent", "updated_at"])
    log_action(actor, "teacher.commission", u, before=str(before), after=str(value))     # applies to future sales only (earnings snapshot the rate)
    return tp


def review_document(actor, doc_id, decision, note=""):
    d = TeacherDocument.objects.select_related("teacher").filter(pk=doc_id).first()
    if not d:
        raise NotFound("Document not found.")
    if decision not in ("approved", "rejected"):
        raise ServiceError("decision must be approved or rejected.", "validation_error", 400)
    note = _reason(note, required=decision == "rejected")
    d.status, d.review_note, d.reviewed_by, d.reviewed_at = decision, note, actor, timezone.now()
    d.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
    log_action(actor, "teacher.document_review", d.teacher, document=d.pk, decision=decision)
    return d


def revoke_invitation(actor, pk):
    inv = TeacherInvitation.objects.filter(pk=pk).first()
    if not inv:
        raise NotFound("Invitation not found.")
    if inv.accepted_at:
        raise Conflict("This invitation was already accepted.", "already_accepted")
    if not inv.revoked_at:
        inv.revoked_at = timezone.now()
        inv.save(update_fields=["revoked_at", "updated_at"])
        log_action(actor, "teacher.invitation_revoked", inv)
    return inv


# ------------------------------------------------------------------ deletion queue
def process_deletion_now(actor, request_id):
    r = AccountDeletionRequest.objects.select_related("user").filter(pk=request_id, cancelled_at__isnull=True, processed_at__isnull=True).first()
    if not r:
        raise NotFound("Deletion request not found.")
    assert_can_manage(actor, r.user)
    log_action(actor, "user.delete_now", r.user)
    services.anonymise_user(r.user)
    r.processed_at = timezone.now()
    r.save(update_fields=["processed_at", "updated_at"])


def cancel_deletion_request(actor, request_id):
    r = AccountDeletionRequest.objects.select_related("user").filter(pk=request_id, cancelled_at__isnull=True, processed_at__isnull=True).first()
    if not r:
        raise NotFound("Deletion request not found.")
    services.cancel_deletion(r.user)
    log_action(actor, "user.deletion_cancelled_by_admin", r.user)


# ------------------------------------------------------------------ bulk import
def import_users(actor, file, *, dry_run=True) -> dict:
    """CSV with header name,email[,mobile][,role]. Roles limited to student/teacher. Validates every row; commits only valid rows when dry_run is False.
    Imported accounts have no password: each person sets one through the OTP password-reset flow."""
    raw = file.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ServiceError("File too large (max 2 MB).", "file_too_large", 400)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ServiceError("The file must be UTF-8 CSV.", "invalid_file", 400)
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or not {"name", "email"} <= set(rows[0].keys()):
        raise ServiceError("The CSV needs a header with at least: name,email.", "invalid_file", 400)
    if len(rows) > MAX_IMPORT_ROWS:
        raise ServiceError(f"At most {MAX_IMPORT_ROWS} rows per import.", "too_many_rows", 400)
    results, seen, created = [], set(), 0
    for i, row in enumerate(rows, start=2):
        email = (row.get("email") or "").strip().lower()
        role = (row.get("role") or "student").strip().lower()
        err = None
        try:
            from django.core.validators import validate_email

            validate_email(email)
        except Exception:
            err = "invalid email"
        if not err and (row.get("name") or "").strip() == "":
            err = "name is required"
        if not err and role not in ("student", "teacher"):
            err = "role must be student or teacher"
        if not err and email in seen:
            err = "duplicate email in file"
        if not err and User.objects.filter(email__iexact=email).exists():
            err = "email already registered"
        seen.add(email)
        if err:
            results.append({"row": i, "email": email, "status": "error", "error": err})
            continue
        if dry_run:
            results.append({"row": i, "email": email, "status": "ok"})
            continue
        try:
            create_user(actor, name=row["name"], email=email, role=role, mobile=(row.get("mobile") or "").strip())
            created += 1
            results.append({"row": i, "email": email, "status": "created"})
        except (ServiceError, Exception) as e:                 # noqa: BLE001 - one bad row never aborts the rest
            results.append({"row": i, "email": email, "status": "error", "error": getattr(e, "message", "could not create")})
    log_action(actor, "user.import", None, rows=len(rows), created=created, dry_run=dry_run)
    return {"dry_run": dry_run, "total": len(rows), "created": created, "errors": sum(1 for r in results if r["status"] == "error"), "results": results}
