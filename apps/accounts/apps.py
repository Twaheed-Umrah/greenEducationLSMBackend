from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"

    def ready(self):
        from . import signals  # noqa: F401
        from apps.catalog.media import register_resolver

        register_resolver("teacher_document", _resolve_teacher_document)


def _resolve_teacher_document(user, oid):
    """Owner, or staff holding teacher.documents, may open a teacher's KYC document. Never anyone else."""
    from apps.rbac.services import user_has_perm

    from .models import TeacherDocument

    if user is None:
        return None
    d = TeacherDocument.objects.filter(pk=oid).first()
    if not d or not (d.teacher_id == user.pk or user_has_perm(user, "teacher.documents")):
        return None
    return d.file
