from celery import shared_task

from . import services


@shared_task(name="apps.payouts.tasks.release_earnings")
def release_earnings():
    return services.release_due_earnings()
