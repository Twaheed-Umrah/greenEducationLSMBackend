from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender="enrollments.Enrollment")
def _enrollment_created(sender, instance, created, **kw):
    if created:
        from .webhooks import emit

        emit("enrollment.created", {"enrollment_id": instance.pk, "course_id": instance.course_id, "user_id": instance.user_id, "source": instance.source})


@receiver(post_save, sender="certificates.Certificate")
def _certificate_issued(sender, instance, created, **kw):
    if created:
        from .webhooks import emit

        emit("certificate.issued", {"certificate_id": instance.pk, "number": instance.number, "course_id": instance.course_id, "user_id": instance.user_id})
