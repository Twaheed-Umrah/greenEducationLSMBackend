from django.apps import AppConfig


class CommerceConfig(AppConfig):
    name = "apps.commerce"

    def ready(self):
        from . import media  # noqa: F401  (registers the invoice download resolver)
