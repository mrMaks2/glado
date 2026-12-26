from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "common"
    verbose_name = "Общие компоненты"

    def ready(self):
        from .admin_localization import install_admin_localization

        install_admin_localization()
