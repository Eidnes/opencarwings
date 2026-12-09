from django.apps import AppConfig


class LeafSpyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "leafspy"
    verbose_name = "LeafSpy upload"

    def ready(self):
        from . import signals  # noqa: F401  (registers the ownership-change handler)
