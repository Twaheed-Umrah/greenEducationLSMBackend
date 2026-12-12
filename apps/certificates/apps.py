from django.apps import AppConfig


class CertificatesConfig(AppConfig):
    name = "apps.certificates"

    def ready(self):
        from apps.catalog.media import register_resolver

        register_resolver("certificate", _resolve_certificate)


def _resolve_certificate(user, oid):
    """Owner may download an ACTIVE certificate; staff with certificate.view and the course's teacher may fetch any."""
    from apps.rbac.services import user_has_perm

    from .models import Certificate
    from .services import ensure_pdf

    if user is None:
        return None
    c = Certificate.objects.filter(pk=oid).select_related("course").first()
    if not c:
        return None
    owner = c.user_id == user.pk and c.status == "active"
    staff = c.course.teacher_id == user.pk or user_has_perm(user, "certificate.view")
    if not (owner or staff):
        return None
    return ensure_pdf(c).pdf
