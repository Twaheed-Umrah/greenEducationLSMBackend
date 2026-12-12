from datetime import timedelta

from celery import shared_task
from django.utils import timezone


@shared_task(name="apps.common.tasks.cleanup_old_exports")
def cleanup_old_exports():
    from .models import ExportJob

    n = 0
    for j in ExportJob.objects.filter(expires_at__lt=timezone.now()).exclude(file="")[:500]:
        j.file.delete(save=False)
        j.file = ""
        j.save(update_fields=["file", "updated_at"])
        n += 1
    return n
