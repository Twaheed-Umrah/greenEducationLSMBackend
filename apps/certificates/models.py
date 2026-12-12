from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel
from apps.common.uploads import private_storage

User = settings.AUTH_USER_MODEL


class CertificateTemplate(TimeStampedModel):
    """Design/wording of the PDF. A course-specific active template wins over the default; with neither, a built-in layout is used."""

    name = models.CharField(max_length=100)
    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.CASCADE, related_name="certificate_templates")
    heading = models.CharField(max_length=120, default="Certificate of Completion")
    body_text = models.CharField(max_length=300, default="has successfully completed the course")
    signer_name = models.CharField(max_length=100, blank=True)
    signer_title = models.CharField(max_length=100, blank=True)
    accent_color = models.CharField(max_length=7, default="#1F3A5F")
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["is_default"], condition=Q(is_default=True), name="one_default_certificate_template")]


class Certificate(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        REVOKED = "revoked"
        SUPERSEDED = "superseded"   # replaced by a re-issue

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="certificates")
    course = models.ForeignKey("catalog.Course", on_delete=models.PROTECT, related_name="certificates")
    enrollment = models.ForeignKey("enrollments.Enrollment", on_delete=models.PROTECT, related_name="certificates")
    number = models.CharField(max_length=40, unique=True)
    verification_code = models.CharField(max_length=40, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    # facts frozen at issue time: later renames/refunds never alter an issued certificate
    holder_name = models.CharField(max_length=150)
    course_title = models.CharField(max_length=200)
    teacher_name = models.CharField(max_length=150, blank=True)
    completed_on = models.DateField()
    score_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    issued_at = models.DateTimeField()
    issued_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # null = automatic
    issue_reason = models.CharField(max_length=300, blank=True)
    template = models.ForeignKey(CertificateTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    signature = models.CharField(max_length=64)
    pdf = models.FileField(upload_to="certificates/", storage=private_storage, blank=True)
    reissue_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="reissues")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    revoke_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ("-issued_at", "-id")
        constraints = [models.UniqueConstraint(fields=["enrollment"], condition=Q(status="active"), name="one_active_certificate_per_enrollment")]
        indexes = [models.Index(fields=["user", "status"])]
