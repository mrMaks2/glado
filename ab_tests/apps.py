from django.apps import AppConfig


class ABTestsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ab_tests"
    verbose_name = "A/B-тесты изображений"

