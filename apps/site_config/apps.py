from django.apps import AppConfig


class Site_configConfig(AppConfig):
    name = "apps.site_config"

    def ready(self):
        from . import signals  # noqa: F401
