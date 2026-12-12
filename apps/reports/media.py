from apps.catalog.media import register_resolver


def _export(user, oid):
    from django.utils import timezone

    from apps.common.models import ExportJob

    j = ExportJob.objects.filter(pk=oid, status="ready").first()
    if user is None or not j or j.requested_by_id != user.pk or not j.file or (j.expires_at and j.expires_at < timezone.now()):
        return None
    return j.file


register_resolver("export", _export)
