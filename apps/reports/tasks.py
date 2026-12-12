from celery import shared_task

from . import services


@shared_task(name="apps.reports.tasks.run_export")
def run_export(job_id):
    services.run_export_job(job_id)


@shared_task(name="apps.reports.tasks.send_scheduled_reports")
def send_scheduled_reports():
    return services.send_scheduled()
