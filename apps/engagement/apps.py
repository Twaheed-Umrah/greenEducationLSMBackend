from django.apps import AppConfig


class EngagementConfig(AppConfig):
    name = "apps.engagement"

    def ready(self):
        from . import media  # noqa: F401  (registers the ticket-attachment resolver)
