from django.apps import AppConfig


class AssessmentsConfig(AppConfig):
    name = "apps.assessments"

    def ready(self):
        from . import media  # noqa: F401  (registers the private-file resolvers)
