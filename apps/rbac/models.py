from django.conf import settings
from django.db import models

from apps.common.models import TimeStampedModel


class Permission(models.Model):
    code = models.CharField(max_length=60, unique=True)
    resource = models.CharField(max_length=40, db_index=True)
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ("code",)

    def __str__(self):
        return self.code


class Role(TimeStampedModel):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=300, blank=True)
    is_system = models.BooleanField(default=False)  # built-in roles cannot be deleted or renamed
    permissions = models.ManyToManyField(Permission, blank=True, related_name="roles")

    def __str__(self):
        return self.code


class UserRole(TimeStampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="role_links")
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="user_links")
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "role"], name="uniq_user_role")]
