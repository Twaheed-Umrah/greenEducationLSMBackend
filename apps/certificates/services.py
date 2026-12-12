"""Certificate issuing, revocation, re-issue, PDF rendering and public verification.
Issuing is idempotent (one active certificate per enrollment, enforced by a partial unique index) and signed (HMAC) so a tampered row fails verification."""
import hashlib
import hmac
import io
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError

from .models import Certificate, CertificateTemplate

logger = logging.getLogger(__name__)


def _key() -> bytes:
    key = settings.CERTIFICATE_SIGNING_KEY
    if key:
        return key.encode()
    if settings.DEBUG or getattr(settings, "TESTING", False):
        return hashlib.sha256(b"cert-signing:" + settings.SECRET_KEY.encode()).digest()
    raise ImproperlyConfigured("CERTIFICATE_SIGNING_KEY must be set outside DEBUG.")


def _sign(number, user_id, course_id, issued_at, holder_name, completed_on) -> str:
    msg = "|".join([number, str(user_id), str(course_id), issued_at.isoformat(), holder_name, completed_on.isoformat()]).encode()
    return hmac.new(_key(), msg, hashlib.sha256).hexdigest()


def signature_valid(cert: Certificate) -> bool:
    expected = _sign(cert.number, cert.user_id, cert.course_id, cert.issued_at, cert.holder_name, cert.completed_on)
    return hmac.compare_digest(expected, cert.signature)


def _new_number() -> str:
    return f"{settings.CERTIFICATE_PREFIX}-{timezone.now():%Y}-{secrets.token_hex(4).upper()}"


def verify_url(cert: Certificate) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/verify/{cert.verification_code}"


def _template_for(course) -> CertificateTemplate | None:
    qs = CertificateTemplate.objects.filter(is_active=True)
    return qs.filter(course=course).first() or qs.filter(is_default=True, course__isnull=True).first()


def _create(enrollment, *, actor=None, reason="", reissue_of=None) -> Certificate:
    user, course = enrollment.user, enrollment.course
    now = timezone.now()
    for _ in range(5):  # number collision is astronomically unlikely, but never fail an issue on it
        number = _new_number()
        completed = (enrollment.completed_at or now).date()
        holder = user.name or user.email
        try:
            with transaction.atomic():
                return Certificate.objects.create(
                    user=user, course=course, enrollment=enrollment, number=number, verification_code=secrets.token_urlsafe(18), holder_name=holder[:150],
                    course_title=course.title, teacher_name=(course.teacher.name or "")[:150], completed_on=completed, issued_at=now, issued_by=actor,
                    issue_reason=reason[:300], template=_template_for(course), reissue_of=reissue_of, score_percent=enrollment.progress_percent,
                    signature=_sign(number, user.pk, course.pk, now, holder[:150], completed))
        except IntegrityError:
            existing = Certificate.objects.filter(enrollment=enrollment, status="active").first()
            if existing and not reissue_of:
                return existing
            if existing:
                raise
    raise ServiceError("Could not allocate a certificate number.", "certificate_number_collision", 500)


def auto_issue(enrollment) -> Certificate | None:
    """Called when completion rules are met. Safe to call repeatedly."""
    if not enrollment.course.certificate_enabled:
        return None
    existing = Certificate.objects.filter(enrollment=enrollment, status="active").first()
    if existing:
        return existing
    cert = _create(enrollment)
    _post_issue(cert)
    return cert


@transaction.atomic
def issue_manual(actor, enrollment, reason: str) -> Certificate:
    if not (reason or "").strip():
        raise ServiceError("A reason is required to issue a certificate manually.", "reason_required", 400)
    if enrollment.status not in ("active", "completed", "expired"):
        raise Conflict("Certificates cannot be issued for revoked or transferred enrollments.", "invalid_enrollment")
    if Certificate.objects.filter(enrollment=enrollment, status="active").exists():
        raise Conflict("An active certificate already exists for this enrollment. Re-issue it instead.", "certificate_exists")
    cert = _create(enrollment, actor=actor, reason=reason)
    log_action(actor, "certificate.issue_manual", cert, reason=reason)
    transaction.on_commit(lambda: _post_issue(cert))
    return cert


def bulk_issue(actor, enrollments, reason: str) -> dict:
    done, skipped = [], []
    for e in enrollments:
        try:
            done.append(issue_manual(actor, e, reason).pk)
        except (Conflict, ServiceError) as exc:
            skipped.append({"enrollment": e.pk, "reason": getattr(exc, "code", "error")})
    return {"issued": done, "skipped": skipped}


@transaction.atomic
def revoke(actor, cert: Certificate, reason: str) -> Certificate:
    c = Certificate.objects.select_for_update().get(pk=cert.pk)
    if c.status != "active":
        raise Conflict("Only active certificates can be revoked.", "invalid_state")
    if not (reason or "").strip():
        raise ServiceError("A reason is required.", "reason_required", 400)
    c.status, c.revoked_at, c.revoked_by, c.revoke_reason = "revoked", timezone.now(), actor, reason[:300]
    c.save(update_fields=["status", "revoked_at", "revoked_by", "revoke_reason", "updated_at"])
    log_action(actor, "certificate.revoke", c, reason=reason)
    return c


@transaction.atomic
def reissue(actor, cert: Certificate, reason: str) -> Certificate:
    """Replaces a certificate (e.g. corrected name). The old one is marked superseded and stops verifying as current."""
    old = Certificate.objects.select_for_update().select_related("enrollment__user", "enrollment__course__teacher").get(pk=cert.pk)
    if old.status != "active":
        raise Conflict("Only an active certificate can be re-issued.", "invalid_state")
    old.status = "superseded"
    old.save(update_fields=["status", "updated_at"])
    new = _create(old.enrollment, actor=actor, reason=reason or "re-issued", reissue_of=old)
    log_action(actor, "certificate.reissue", new, previous=old.pk, reason=reason)
    transaction.on_commit(lambda: _post_issue(new, notify_user=False))
    return new


def _post_issue(cert: Certificate, notify_user: bool = True):
    try:
        ensure_pdf(cert)
    except Exception:
        logger.exception("certificate PDF generation failed for %s (will retry on download)", cert.pk)
    if notify_user:
        try:
            from apps.engagement.notifications import notify

            notify(cert.user, "certificate_issued", {"course": cert.course_title, "number": cert.number}, dedupe_key=f"certificate:{cert.pk}")
        except Exception:
            logger.exception("certificate notification failed")


# ------------------------------------------------------------------ PDF
def _qr_png(url: str) -> bytes:
    import qrcode

    img = qrcode.make(url, box_size=4, border=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_pdf(cert: Certificate) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    t = cert.template
    heading = t.heading if t else "Certificate of Completion"
    body = t.body_text if t else "has successfully completed the course"
    try:
        accent = colors.HexColor(t.accent_color if t else "#1F3A5F")
    except Exception:
        accent = colors.HexColor("#1F3A5F")
    w, h = landscape(A4)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(w, h))
    c.setTitle(f"Certificate {cert.number}")
    c.setStrokeColor(accent)
    c.setLineWidth(6)
    c.rect(24, 24, w - 48, h - 48)
    c.setLineWidth(1)
    c.rect(36, 36, w - 72, h - 72)
    c.setFillColor(accent)
    c.setFont("Helvetica-Bold", 34)
    c.drawCentredString(w / 2, h - 120, heading)
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 16)
    c.drawCentredString(w / 2, h - 175, "This is to certify that")
    c.setFont("Helvetica-Bold", 30)
    c.drawCentredString(w / 2, h - 225, cert.holder_name)
    c.setFont("Helvetica", 16)
    c.drawCentredString(w / 2, h - 270, body)
    c.setFont("Helvetica-Bold", 22)
    c.drawCentredString(w / 2, h - 310, cert.course_title[:80])
    c.setFont("Helvetica", 13)
    c.drawCentredString(w / 2, h - 345, f"Completed on {cert.completed_on:%d %B %Y}")
    c.setFont("Helvetica", 11)
    signer = (t.signer_name if t and t.signer_name else cert.teacher_name)
    if signer:
        c.line(w / 2 - 90, 120, w / 2 + 90, 120)
        c.drawCentredString(w / 2, 104, signer)
        if t and t.signer_title:
            c.setFont("Helvetica", 9)
            c.drawCentredString(w / 2, 91, t.signer_title)
    c.setFont("Helvetica", 9)
    c.setFillColor(colors.grey)
    c.drawString(60, 70, f"Certificate no. {cert.number}")
    c.drawString(60, 58, f"Verify: {verify_url(cert)}")
    c.drawRightString(w - 60, 58, settings.SITE_NAME)
    c.drawImage(ImageReader(io.BytesIO(_qr_png(verify_url(cert)))), w - 150, 70, 80, 80)
    c.showPage()
    c.save()
    return buf.getvalue()


def ensure_pdf(cert: Certificate) -> Certificate:
    if cert.pdf and cert.pdf.storage.exists(cert.pdf.name):
        return cert
    cert.pdf.save(f"{cert.number}.pdf", ContentFile(render_pdf(cert)), save=False)
    Certificate.objects.filter(pk=cert.pk).update(pdf=cert.pdf.name)
    return cert


# ------------------------------------------------------------------ verification / sharing
def verify(code: str) -> dict:
    """Public verification. Reveals only what is printed on the certificate (never the email)."""
    cert = Certificate.objects.filter(verification_code=code or "").first()
    if not cert:
        raise NotFound("No certificate matches this code.")
    authentic = signature_valid(cert)
    valid = authentic and cert.status == "active"
    return {"valid": valid, "status": cert.status if authentic else "tampered", "number": cert.number, "holder_name": cert.holder_name,
            "course_title": cert.course_title, "issued_at": cert.issued_at, "completed_on": cert.completed_on, "issuer": settings.SITE_NAME,
            "revoked_at": cert.revoked_at if cert.status == "revoked" else None}


def linkedin_share(cert: Certificate) -> dict:
    """Parameters for LinkedIn's 'Add to profile' flow."""
    issued = cert.issued_at
    params = {"startTask": "CERTIFICATION_NAME", "name": cert.course_title, "organizationName": settings.SITE_NAME, "issueYear": issued.year,
              "issueMonth": issued.month, "certUrl": verify_url(cert), "certId": cert.number}
    return {"add_to_profile_url": "https://www.linkedin.com/profile/add?" + urlencode(params), "params": params}
