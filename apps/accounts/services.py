"""Accounts business logic: registration, OTP, login (lockout/CAPTCHA/2FA), sessions & tokens, profile security, deletion, teacher invites."""
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.state import token_backend
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.common import crypto
from apps.common.audit import log_action
from apps.common.captcha import captcha_configured, verify_captcha
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError

from .models import (AccountDeletionRequest, ConsentRecord, ImpersonationSession, LoginHistory, OTPCode, Profile, TeacherAgreement, TeacherInvitation, TeacherProfile,
                     TwoFactor, User, UserSession)

logger = logging.getLogger(__name__)
TEACHER_AGREEMENT_VERSION = "1"


# ----------------------------------------------------------------------------- helpers
def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _otp_hmac(target: str, purpose: str, code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"{target}|{purpose}|{code}".encode(), hashlib.sha256).hexdigest()


def norm_email(e: str) -> str:
    return (e or "").strip().lower()


def norm_mobile(m: str) -> str:
    m = "".join(ch for ch in (m or "") if ch.isdigit() or ch == "+")
    return m


def check_password_strength(pw: str, user=None):
    try:
        validate_password(pw, user)
    except DjangoValidationError as e:
        raise ServiceError(" ".join(e.messages), "weak_password", 400, {"password": list(e.messages)})


def _unique_teacher_slug(name: str) -> str:
    base = slugify(name)[:60] or "teacher"
    slug, i = base, 1
    while TeacherProfile.objects.filter(slug=slug).exists():
        i += 1
        slug = f"{base}-{i}"
    return slug


# ----------------------------------------------------------------------------- OTP
def deliver_otp(otp: OTPCode, code: str):
    """Queue delivery. The code is encrypted while in the broker so it never sits in Redis in plaintext."""
    from .tasks import send_otp

    payload = crypto.encrypt(code)
    send_otp.delay(otp.pk, payload)


def issue_otp(*, target: str, channel: str, purpose: str, user: User | None = None) -> OTPCode:
    target = norm_email(target) if channel == "email" else norm_mobile(target)
    last = OTPCode.objects.filter(target=target, purpose=purpose).order_by("-created_at").first()
    if last and last.created_at > timezone.now() - timedelta(seconds=settings.OTP_RESEND_COOLDOWN_SECONDS) and not last.used_at:
        raise ServiceError("Please wait a little before requesting another code.", "otp_cooldown", 429)
    OTPCode.objects.filter(target=target, purpose=purpose, used_at__isnull=True).update(used_at=timezone.now())  # invalidate older codes
    code = "".join(secrets.choice("0123456789") for _ in range(settings.OTP_LENGTH))
    otp = OTPCode.objects.create(target=target, channel=channel, purpose=purpose, user=user, code_hash=_otp_hmac(target, purpose, code),
                                 expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES))
    transaction.on_commit(lambda: deliver_otp(otp, code))
    return otp


def verify_otp(*, target: str, purpose: str, code: str) -> OTPCode:
    target_n = norm_email(target) if "@" in target else norm_mobile(target)
    with transaction.atomic():
        otp = OTPCode.objects.select_for_update().filter(target=target_n, purpose=purpose, used_at__isnull=True).order_by("-created_at").first()
        if not otp:
            raise ServiceError("The code is invalid or has expired.", "invalid_otp", 400)
        if otp.expires_at < timezone.now():
            raise ServiceError("The code is invalid or has expired.", "invalid_otp", 400)
        if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
            otp.used_at = timezone.now()
            otp.save(update_fields=["used_at", "updated_at"])
            raise ServiceError("Too many incorrect attempts. Request a new code.", "otp_attempts_exceeded", 429)
        otp.attempts += 1
        ok = hmac.compare_digest(otp.code_hash, _otp_hmac(target_n, purpose, str(code or "")))
        if ok:
            otp.used_at = timezone.now()
        otp.save(update_fields=["attempts", "used_at", "updated_at"])
    if not ok:
        raise ServiceError("The code is invalid or has expired.", "invalid_otp", 400)
    return otp


# ----------------------------------------------------------------------------- registration
def _record_consents(user, ip, *, marketing=False):
    ConsentRecord.objects.bulk_create([ConsentRecord(user=user, kind="terms", ip_address=ip), ConsentRecord(user=user, kind="privacy", ip_address=ip),
                                       *([ConsentRecord(user=user, kind="marketing", ip_address=ip)] if marketing else [])])


def _warn_existing(email: str):
    from apps.engagement import providers

    try:
        providers.send_email(email, f"Sign-up attempt on {settings.SITE_NAME}", f"Someone tried to create an account with this email address. If it was you, you already have an account: "
                             f"log in or reset your password. If not, you can ignore this message.")
    except Exception:
        logger.warning("could not send duplicate-signup notice", exc_info=True)


def register(*, role: str, name: str, email: str, password: str, mobile: str = "", accept_terms: bool, accept_privacy: bool, ip=None, marketing=False, teacher: dict | None = None):
    """Anti-enumeration: an existing email yields the same outcome as a new signup (the real owner is emailed instead)."""
    from apps.site_config.services import feature_enabled

    if role == "teacher" and not feature_enabled("teacher_signup_open"):
        raise ServiceError("Teacher sign-up is currently closed.", "signup_closed", 403)
    if not feature_enabled("registration_open"):
        raise ServiceError("Registration is currently closed.", "signup_closed", 403)
    if not (accept_terms and accept_privacy):
        raise ServiceError("You must accept the terms and privacy policy.", "consent_required", 400, {"accept_terms": ["Required."]})
    email = norm_email(email)
    check_password_strength(password)
    mobile = norm_mobile(mobile)
    if User.objects.filter(email__iexact=email).exists():
        transaction.on_commit(lambda: _warn_existing(email))
        return None
    if mobile and User.objects.filter(mobile=mobile, mobile_verified_at__isnull=False).exists():
        raise ServiceError("This mobile number is already in use.", "mobile_in_use", 409)
    try:
        with transaction.atomic():
            user = User(email=email, name=name.strip(), mobile=mobile, role=role)
            user.set_password(password)
            user.password_changed_at = timezone.now()
            user.save()
            Profile.objects.get_or_create(user=user)
            _record_consents(user, ip, marketing=marketing)
            if role == "teacher":
                t = teacher or {}
                tp, _ = TeacherProfile.objects.get_or_create(user=user, defaults={"slug": _unique_teacher_slug(name)})
                tp.headline, tp.bio = (t.get("headline") or "")[:150], t.get("bio") or ""
                tp.expertise, tp.experience_years = t.get("expertise") or [], t.get("experience_years") or 0
                tp.qualifications = t.get("qualifications") or ""
                tp.save()
                TeacherAgreement.objects.get_or_create(teacher=user, version=TEACHER_AGREEMENT_VERSION, defaults={"ip_address": ip})
            issue_otp(target=email, channel="email", purpose="email_verify", user=user)
    except IntegrityError:
        logger.warning("registration race on %s", email, exc_info=True)
        return None
    log_action(user, "auth.register", user, role=role)
    return user


def verify_email(email: str, code: str) -> User:
    verify_otp(target=email, purpose="email_verify", code=code)
    user = User.objects.filter(email__iexact=norm_email(email)).first()
    if not user:
        raise ServiceError("The code is invalid or has expired.", "invalid_otp")
    if not user.email_verified_at:
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at"])
        log_action(user, "auth.email_verified", user)
    return user


def resend_verification(email: str):
    user = User.objects.filter(email__iexact=norm_email(email), email_verified_at__isnull=True, status="active").first()
    if user:  # silently do nothing otherwise (no enumeration)
        try:
            issue_otp(target=user.email, channel="email", purpose="email_verify", user=user)
        except ServiceError as e:
            if e.code != "otp_cooldown":
                raise


# ----------------------------------------------------------------------------- login
def _fail(identifier, user, reason, ip, ua):
    LoginHistory.objects.create(user=user, identifier=identifier[:254], success=False, reason=reason, ip_address=ip, user_agent=(ua or "")[:300])


def _recent_failures(identifier: str) -> int:
    since = timezone.now() - timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
    last_ok = LoginHistory.objects.filter(identifier=identifier, success=True, created_at__gte=since).order_by("-created_at").first()
    qs = LoginHistory.objects.filter(identifier=identifier, success=False, created_at__gte=since, reason__in=["bad_password", "bad_totp", "unknown_user", "bad_otp"])
    if last_ok:
        qs = qs.filter(created_at__gt=last_ok.created_at)
    return qs.count()


def find_user(identifier: str) -> User | None:
    ident = (identifier or "").strip()
    if "@" in ident:
        return User.objects.filter(email__iexact=ident).first()
    m = norm_mobile(ident)
    return User.objects.filter(mobile=m, mobile_verified_at__isnull=False).first() if m else None


_DUMMY_HASH = None


def _burn_password_time(password):
    """Constant-ish timing for unknown accounts so response time does not reveal whether an account exists."""
    global _DUMMY_HASH
    from django.contrib.auth.hashers import check_password, make_password

    if _DUMMY_HASH is None:
        _DUMMY_HASH = make_password("dummy-password-for-timing")
    check_password(password, _DUMMY_HASH)


def login(*, identifier: str, password: str, ip=None, ua="", captcha_token="", totp_code="", remember_me=False) -> dict:
    ident = (identifier or "").strip().lower()
    failures = _recent_failures(ident)
    if failures >= settings.LOGIN_FAILURES_BEFORE_LOCKOUT:
        raise ServiceError("Too many failed attempts. Try again later or reset your password.", "account_locked", 429)
    if failures >= settings.LOGIN_FAILURES_BEFORE_CAPTCHA:
        if not captcha_configured():
            raise ServiceError("Additional verification is required but unavailable. Please try again later.", "captcha_required", 429)
        if not verify_captcha(captcha_token, ip):
            raise ServiceError("Please complete the CAPTCHA.", "captcha_required", 400)
    user = find_user(ident)
    if not user:
        _burn_password_time(password)
        _fail(ident, None, "unknown_user", ip, ua)
        raise ServiceError("Invalid credentials.", "invalid_credentials", 401)
    if not user.check_password(password):
        _fail(ident, user, "bad_password", ip, ua)
        raise ServiceError("Invalid credentials.", "invalid_credentials", 401)
    if user.status == "blocked":
        _fail(ident, user, "blocked", ip, ua)
        raise ServiceError("This account has been blocked. Contact support.", "account_blocked", 403)
    if user.status in ("deactivated", "deleted"):
        _fail(ident, user, "inactive", ip, ua)
        raise ServiceError("This account is not active.", "account_inactive", 403)
    if not user.email_verified_at:
        _fail(ident, user, "unverified", ip, ua)
        raise ServiceError("Please verify your email address first.", "email_not_verified", 403)
    mfa = False
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    if tf:
        if not totp_code:
            raise ServiceError("A verification code is required.", "mfa_required", 401)
        if not verify_totp(tf, totp_code):
            _fail(ident, user, "bad_totp", ip, ua)
            raise ServiceError("Invalid credentials.", "invalid_credentials", 401)
        mfa = True
    if user.status == "pending_deletion":  # logging in during the grace period cancels the deletion
        cancel_deletion(user)
    LoginHistory.objects.create(user=user, identifier=ident, success=True, ip_address=ip, user_agent=(ua or "")[:300])
    User.objects.filter(pk=user.pk).update(last_login=timezone.now(), last_login_ip=ip)
    tokens = issue_tokens(user, {"ip": ip, "ua": ua}, remember_me=remember_me, mfa=mfa)
    return {**tokens, "user": {"id": user.pk, "name": user.name, "email": user.email, "role": user.role}}


# ----------------------------------------------------------------------------- tokens & sessions
def _sess_key(sid):
    return f"sess:{sid}"


def issue_tokens(user: User, meta: dict | None, *, remember_me=False, mfa=False, impersonator: User | None = None) -> dict:
    meta = meta or {}
    days = settings.REFRESH_TOKEN_REMEMBER_DAYS if remember_me else settings.REFRESH_TOKEN_DAYS
    now = timezone.now()
    with transaction.atomic():
        # cap concurrent sessions: revoke the oldest beyond the limit
        live = list(UserSession.objects.select_for_update().filter(user=user, revoked_at__isnull=True, expires_at__gt=now).order_by("created_at"))
        for old in live[: max(0, len(live) - settings.MAX_ACTIVE_SESSIONS + 1)]:
            _revoke(old, "session_limit")
        refresh = RefreshToken()
        refresh.set_exp(lifetime=timedelta(days=days))
        refresh["user_id"], refresh["token_type"] = user.pk, "refresh"
        sess = UserSession.objects.create(user=user, refresh_jti=refresh["jti"], device=(meta.get("ua") or "")[:200], ip_address=meta.get("ip"),
                                          expires_at=now + timedelta(days=days), mfa_verified=mfa, impersonator=impersonator)
        refresh["sid"], refresh["rm"] = sess.pk, bool(remember_me)
    return {"access": _access_for(user, sess, mfa), "refresh": str(refresh), "session_id": sess.pk}


def _access_for(user, sess, mfa):
    at = AccessToken()
    at["user_id"], at["sid"], at["mfa"] = user.pk, sess.pk, bool(mfa)
    if sess.impersonator_id:
        at["imp"] = sess.impersonator_id
    return str(at)


def _revoke(sess: UserSession, reason: str):
    if sess.revoked_at:
        return
    sess.revoked_at, sess.revoke_reason = timezone.now(), reason
    sess.save(update_fields=["revoked_at", "revoke_reason", "updated_at"])
    try:
        cache.set(_sess_key(sess.pk), "revoked", settings.REFRESH_TOKEN_REMEMBER_DAYS * 86400)
    except Exception:
        logger.warning("could not cache session revocation", exc_info=True)


def revoke_session(user: User, session_id: int, reason="logout") -> bool:
    s = UserSession.objects.filter(pk=session_id, user=user).first()
    if not s:
        return False
    _revoke(s, reason)
    return True


def revoke_all_sessions(user: User, *, except_session_id=None, reason="logout_all"):
    for s in UserSession.objects.filter(user=user, revoked_at__isnull=True):
        if s.pk != except_session_id:
            _revoke(s, reason)
    if except_session_id is None:
        User.objects.filter(pk=user.pk).update(tokens_valid_after=timezone.now())


def session_is_valid(sid: int) -> bool:
    try:
        v = cache.get(_sess_key(sid))
        if v == "ok":
            return True
        if v == "revoked":
            return False
    except Exception:
        pass
    s = UserSession.objects.filter(pk=sid).first()
    ok = bool(s and not s.revoked_at and s.expires_at > timezone.now())
    try:
        cache.set(_sess_key(sid), "ok" if ok else "revoked", 60 if ok else 3600)
    except Exception:
        pass
    return ok


def refresh_tokens(refresh_str: str, meta: dict | None = None) -> dict:
    """Rotates the refresh token. Presenting an already-rotated token (reuse) revokes the entire session."""
    try:
        payload = token_backend.decode(refresh_str, verify=True)
    except TokenError:
        raise ServiceError("Invalid or expired refresh token.", "invalid_token", 401)
    if payload.get("token_type") != "refresh" or "sid" not in payload:
        raise ServiceError("Invalid or expired refresh token.", "invalid_token", 401)
    reuse = False
    with transaction.atomic():
        sess = UserSession.objects.select_for_update().select_related("user").filter(pk=payload["sid"], user_id=payload.get("user_id")).first()
        if not sess or sess.revoked_at or sess.expires_at <= timezone.now():
            raise ServiceError("Your session has ended. Please log in again.", "session_ended", 401)
        if sess.refresh_jti != payload["jti"]:
            reuse = True
            _revoke(sess, "token_reuse")
        else:
            user = sess.user
            if user.status != "active" or (user.tokens_valid_after and payload.get("iat", 0) < int(user.tokens_valid_after.timestamp())):
                _revoke(sess, "account_state")
                raise ServiceError("Your session has ended. Please log in again.", "session_ended", 401)
            new = RefreshToken()
            remaining = sess.expires_at - timezone.now()
            new.set_exp(lifetime=remaining)
            new["user_id"], new["token_type"], new["sid"], new["rm"] = user.pk, "refresh", sess.pk, payload.get("rm", False)
            sess.refresh_jti, sess.last_seen_at = new["jti"], timezone.now()
            sess.save(update_fields=["refresh_jti", "last_seen_at", "updated_at"])
    if reuse:  # raised outside the atomic block so the revocation above is committed
        log_action(None, "auth.refresh_reuse_detected", sess.user, session=sess.pk)
        raise ServiceError("Your session has ended. Please log in again.", "session_ended", 401)
    return {"access": _access_for(sess.user, sess, sess.mfa_verified), "refresh": str(new)}


# ----------------------------------------------------------------------------- password / email / mobile
def change_password(user: User, current: str, new: str, *, keep_session_id=None):
    if not user.check_password(current):
        raise ServiceError("Current password is incorrect.", "invalid_credentials", 400)
    if current == new:
        raise ServiceError("Choose a password you have not used just now.", "weak_password")
    check_password_strength(new, user)
    user.set_password(new)
    user.password_changed_at = timezone.now()
    user.save(update_fields=["password", "password_changed_at"])
    revoke_all_sessions(user, except_session_id=keep_session_id, reason="password_changed")
    log_action(user, "auth.password_changed", user)


def request_password_reset(email: str):
    user = User.objects.filter(email__iexact=norm_email(email), status="active").first()
    if user:  # identical response either way
        try:
            issue_otp(target=user.email, channel="email", purpose="password_reset", user=user)
        except ServiceError as e:
            if e.code != "otp_cooldown":
                raise


def reset_password(email: str, code: str, new_password: str):
    verify_otp(target=email, purpose="password_reset", code=code)
    user = User.objects.filter(email__iexact=norm_email(email), status="active").first()
    if not user:
        raise ServiceError("The code is invalid or has expired.", "invalid_otp")
    check_password_strength(new_password, user)
    user.set_password(new_password)
    user.password_changed_at = timezone.now()
    user.save(update_fields=["password", "password_changed_at"])
    revoke_all_sessions(user, reason="password_reset")
    log_action(user, "auth.password_reset", user)


def request_email_change(user: User, new_email: str, password: str):
    new_email = norm_email(new_email)
    if not user.check_password(password):
        raise ServiceError("Password is incorrect.", "invalid_credentials")
    if User.objects.filter(email__iexact=new_email).exists():
        raise ServiceError("If this address can be used, a code has been sent to it.", "email_change_requested", 200)  # no enumeration
    issue_otp(target=new_email, channel="email", purpose="email_change", user=user)


def confirm_email_change(user: User, new_email: str, code: str):
    verify_otp(target=new_email, purpose="email_change", code=code)
    new_email = norm_email(new_email)
    if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        raise Conflict("This email address is not available.", "email_in_use")
    old = user.email
    user.email, user.email_verified_at = new_email, timezone.now()
    user.save(update_fields=["email", "email_verified_at"])
    revoke_all_sessions(user, reason="email_changed")
    log_action(user, "auth.email_changed", user, old=old)


def request_mobile_verification(user: User, mobile: str):
    mobile = norm_mobile(mobile)
    if not mobile or len(mobile) < 8:
        raise ServiceError("Enter a valid mobile number.", "invalid_mobile")
    if User.objects.filter(mobile=mobile, mobile_verified_at__isnull=False).exclude(pk=user.pk).exists():
        raise ServiceError("This mobile number is already in use.", "mobile_in_use", 409)
    issue_otp(target=mobile, channel="sms", purpose="mobile_verify", user=user)


def confirm_mobile(user: User, mobile: str, code: str):
    verify_otp(target=mobile, purpose="mobile_verify", code=code)
    user.mobile, user.mobile_verified_at = norm_mobile(mobile), timezone.now()
    user.save(update_fields=["mobile", "mobile_verified_at"])
    log_action(user, "auth.mobile_verified", user)


# ----------------------------------------------------------------------------- two-factor (TOTP)
def verify_totp(tf: TwoFactor, code: str) -> bool:
    code = (code or "").strip().replace(" ", "")
    if pyotp.TOTP(tf.secret).verify(code, valid_window=1):
        return True
    h = _hash(code)
    if h in (tf.backup_codes or []):  # single-use backup code
        tf.backup_codes = [c for c in tf.backup_codes if c != h]
        tf.save(update_fields=["backup_codes", "updated_at"])
        return True
    return False


def start_2fa(user: User) -> dict:
    tf, _ = TwoFactor.objects.get_or_create(user=user, defaults={"secret": pyotp.random_base32()})
    if tf.confirmed_at:
        raise Conflict("Two-factor authentication is already enabled.", "mfa_already_enabled")
    return {"secret": tf.secret, "otpauth_url": pyotp.TOTP(tf.secret).provisioning_uri(name=user.email, issuer_name=settings.TOTP_ISSUER)}


def confirm_2fa(user: User, code: str) -> list[str]:
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=True).first()
    if not tf or not pyotp.TOTP(tf.secret).verify(code.strip(), valid_window=1):
        raise ServiceError("Invalid code.", "invalid_otp")
    codes = [secrets.token_hex(4) for _ in range(8)]
    tf.confirmed_at, tf.backup_codes = timezone.now(), [_hash(c) for c in codes]
    tf.save()
    log_action(user, "auth.2fa_enabled", user)
    return codes  # shown once


def disable_2fa(user: User, password: str, code: str):
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    if not tf:
        raise NotFound("Two-factor authentication is not enabled.")
    if not user.check_password(password) or not verify_totp(tf, code):
        raise ServiceError("Invalid credentials.", "invalid_credentials")
    tf.delete()
    revoke_all_sessions(user, reason="2fa_disabled")
    log_action(user, "auth.2fa_disabled", user)


def step_up_mfa(user: User, session_id: int, code: str) -> str:
    """Upgrade the current session to MFA-verified (needed by roles that require MFA) and return a fresh access token."""
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    if not tf or not verify_totp(tf, code):
        raise ServiceError("Invalid code.", "invalid_otp")
    sess = UserSession.objects.get(pk=session_id, user=user)
    sess.mfa_verified = True
    sess.save(update_fields=["mfa_verified", "updated_at"])
    return _access_for(user, sess, True)


# ----------------------------------------------------------------------------- deletion & privacy
def request_deletion(user: User, password: str, reason=""):
    if not user.check_password(password):
        raise ServiceError("Password is incorrect.", "invalid_credentials")
    if user.role in ("super_admin", "admin"):
        raise Forbidden("Admin accounts cannot be self-deleted.", "not_allowed")
    when = timezone.now() + timedelta(days=settings.ACCOUNT_DELETION_GRACE_DAYS)
    with transaction.atomic():
        AccountDeletionRequest.objects.filter(user=user, cancelled_at__isnull=True, processed_at__isnull=True).update(cancelled_at=timezone.now())
        AccountDeletionRequest.objects.create(user=user, scheduled_for=when, reason=reason[:300])
        user.status = "pending_deletion"
        user.save(update_fields=["status"])
    revoke_all_sessions(user, reason="deletion_requested")
    log_action(user, "account.deletion_requested", user, scheduled_for=when)
    return when


def cancel_deletion(user: User):
    n = AccountDeletionRequest.objects.filter(user=user, cancelled_at__isnull=True, processed_at__isnull=True).update(cancelled_at=timezone.now())
    if user.status == "pending_deletion":
        user.status = "active"
        user.save(update_fields=["status"])
    if n:
        log_action(user, "account.deletion_cancelled", user)
    return bool(n)


def anonymise_user(user: User):
    """Irreversibly strips personal data while keeping financial/academic records (orders, certificates) referentially intact."""
    with transaction.atomic():
        tag = uuid.uuid4().hex[:12]
        user.email, user.name, user.mobile = f"deleted-{tag}@deleted.invalid", "Deleted user", ""
        user.status, user.is_active = "deleted", False
        user.set_unusable_password()
        user.email_verified_at = user.mobile_verified_at = None
        user.save()
        p = Profile.objects.filter(user=user).first()
        if p:
            p.avatar, p.bio, p.date_of_birth, p.notification_preferences = "", "", None, {}
            p.save()
        tp = TeacherProfile.objects.filter(user=user).first()
        if tp:
            tp.bank_account_name = tp.bank_account_number = tp.bank_ifsc = tp.pan = tp.gstin = tp.upi_id = ""
            tp.bio, tp.headline, tp.website, tp.social_links = "", "", "", {}
            tp.save()
        user.documents.all().delete()
        TwoFactor.objects.filter(user=user).delete()
    revoke_all_sessions(user, reason="deleted")
    log_action(None, "account.anonymised", user)


def export_personal_data(user: User) -> dict:
    prof = getattr(user, "profile", None)
    from apps.commerce.models import Order
    from apps.enrollments.models import Enrollment

    return {"account": {"id": user.pk, "name": user.name, "email": user.email, "mobile": user.mobile, "role": user.role, "joined": user.date_joined},
            "profile": {"bio": prof.bio, "country": prof.country, "language": prof.language, "timezone": prof.timezone} if prof else {},
            "consents": list(user.consents.values("kind", "version", "granted", "created_at")),
            "logins": list(user.login_history.values("success", "ip_address", "created_at")[:200]),
            "enrollments": list(Enrollment.objects.filter(user=user).values("course__title", "status", "progress_percent", "created_at")),
            "orders": list(Order.objects.filter(user=user).values("number", "status", "total", "created_at"))}


# ----------------------------------------------------------------------------- teacher invitations
def invite_teacher(actor: User, email: str, name="", commission=None) -> tuple[TeacherInvitation, str]:
    email = norm_email(email)
    if User.objects.filter(email__iexact=email).exists():
        raise Conflict("A user with this email already exists.", "email_in_use")
    raw = secrets.token_urlsafe(32)
    inv = TeacherInvitation.objects.create(email=email, name=name, token_hash=_hash(raw), invited_by=actor, commission_percent=commission,
                                           expires_at=timezone.now() + timedelta(days=settings.TEACHER_INVITE_TTL_DAYS))
    log_action(actor, "teacher.invited", inv, email=email)
    link = f"{settings.FRONTEND_URL.rstrip('/')}/teacher/accept-invite?token={raw}"
    from apps.engagement import providers

    try:
        providers.send_email(email, f"You're invited to teach on {settings.SITE_NAME}", f"Hello {name or ''},\n\nYou have been invited to join as a teacher. Accept the invitation (valid {settings.TEACHER_INVITE_TTL_DAYS} days): {link}")
    except Exception:
        logger.warning("invitation email failed", exc_info=True)
    return inv, raw


def accept_invitation(raw_token: str, name: str, password: str, ip=None) -> User:
    inv = TeacherInvitation.objects.filter(token_hash=_hash(raw_token or "")).first()
    if not inv or inv.accepted_at or inv.revoked_at or inv.expires_at < timezone.now():
        raise ServiceError("This invitation is invalid or has expired.", "invalid_invitation", 400)
    check_password_strength(password)
    with transaction.atomic():
        inv = TeacherInvitation.objects.select_for_update().get(pk=inv.pk)
        if inv.accepted_at:
            raise ServiceError("This invitation is invalid or has expired.", "invalid_invitation", 400)
        if User.objects.filter(email__iexact=inv.email).exists():
            raise Conflict("A user with this email already exists.", "email_in_use")
        user = User(email=inv.email, name=(name or inv.name or inv.email.split("@")[0]).strip(), role="teacher", email_verified_at=timezone.now())  # invite = verified email, pre-approved
        user.set_password(password)
        user.password_changed_at = timezone.now()
        user.save()
        Profile.objects.get_or_create(user=user)
        TeacherProfile.objects.create(user=user, slug=_unique_teacher_slug(user.name), approval_status="approved", approved_at=timezone.now(), approved_by=inv.invited_by,
                                      commission_percent=inv.commission_percent)
        TeacherAgreement.objects.get_or_create(teacher=user, version=TEACHER_AGREEMENT_VERSION, defaults={"ip_address": ip})
        _record_consents(user, ip)
        inv.accepted_at = timezone.now()
        inv.save(update_fields=["accepted_at", "updated_at"])
    log_action(user, "teacher.invitation_accepted", user)
    return user


# ----------------------------------------------------------------------------- impersonation
def start_impersonation(admin: User, target: User, reason: str, meta: dict | None = None) -> dict:
    if not reason.strip():
        raise ServiceError("A reason is required.", "reason_required")
    if target.role in ("super_admin", "admin") or target.pk == admin.pk:
        raise Forbidden("This account cannot be impersonated.", "not_allowed")
    tokens = issue_tokens(target, meta, impersonator=admin)
    sess = UserSession.objects.get(pk=tokens["session_id"])
    sess.expires_at = timezone.now() + timedelta(minutes=settings.IMPERSONATION_MAX_MINUTES)
    sess.save(update_fields=["expires_at", "updated_at"])
    ImpersonationSession.objects.create(admin=admin, target=target, reason=reason[:300], session=sess, ip_address=(meta or {}).get("ip"))
    log_action(admin, "impersonation.start", target, reason=reason)
    tokens.pop("refresh")  # impersonation access cannot be silently extended
    return tokens


def end_impersonation(session_id: int, actor: User):
    s = UserSession.objects.filter(pk=session_id, impersonator__isnull=False).first()
    if s:
        _revoke(s, "impersonation_end")
        ImpersonationSession.objects.filter(session=s, ended_at__isnull=True).update(ended_at=timezone.now())
        log_action(s.impersonator, "impersonation.end", s.user)


# ----------------------------------------------------------------------------- OTP login (passwordless)
def request_login_otp(identifier: str):
    """Identical response whether or not the account exists. Disabled by the `login.allow_otp_login` platform setting."""
    from apps.site_config.services import get_setting

    if not get_setting("login.allow_otp_login", True):
        raise ServiceError("OTP login is not enabled.", "otp_login_disabled", 403)
    ident = (identifier or "").strip()
    user = find_user(ident)
    if user and user.status == "active" and user.email_verified_at:
        channel = "email" if "@" in ident else "sms"
        try:
            issue_otp(target=ident, channel=channel, purpose="login", user=user)
        except ServiceError as e:
            if e.code != "otp_cooldown":
                raise


def login_with_otp(*, identifier: str, code: str, ip=None, ua="", totp_code="", remember_me=False) -> dict:
    from apps.site_config.services import get_setting

    if not get_setting("login.allow_otp_login", True):
        raise ServiceError("OTP login is not enabled.", "otp_login_disabled", 403)
    ident = (identifier or "").strip().lower()
    if _recent_failures(ident) >= settings.LOGIN_FAILURES_BEFORE_LOCKOUT:
        raise ServiceError("Too many failed attempts. Try again later.", "account_locked", 429)
    user = find_user(ident)
    try:
        verify_otp(target=ident, purpose="login", code=code)
    except ServiceError:
        _fail(ident, user, "bad_otp", ip, ua)
        raise
    if not user or user.status in ("blocked", "deactivated", "deleted") or not user.email_verified_at:
        _fail(ident, user, "inactive", ip, ua)
        raise ServiceError("Invalid credentials.", "invalid_credentials", 401)
    mfa = False
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    if tf:
        if not totp_code:
            raise ServiceError("A verification code is required.", "mfa_required", 401)
        if not verify_totp(tf, totp_code):
            _fail(ident, user, "bad_totp", ip, ua)
            raise ServiceError("Invalid credentials.", "invalid_credentials", 401)
        mfa = True
    if user.status == "pending_deletion":
        cancel_deletion(user)
    LoginHistory.objects.create(user=user, identifier=ident, success=True, ip_address=ip, user_agent=(ua or "")[:300])
    User.objects.filter(pk=user.pk).update(last_login=timezone.now(), last_login_ip=ip)
    tokens = issue_tokens(user, {"ip": ip, "ua": ua}, remember_me=remember_me, mfa=mfa)
    return {**tokens, "user": {"id": user.pk, "name": user.name, "email": user.email, "role": user.role}}
