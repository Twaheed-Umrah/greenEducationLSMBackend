from django.db.models.signals import post_migrate
from django.dispatch import receiver


@receiver(post_migrate)
def seed_rbac(sender, **kwargs):
    if getattr(sender, "name", "") != "apps.rbac":
        return
    from .services import seed_defaults

    seed_defaults()
