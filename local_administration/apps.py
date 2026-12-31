from django.apps import AppConfig


class LocalAdministrationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "local_administration"
    verbose_name = "Administração local"
