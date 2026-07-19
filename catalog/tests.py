from importlib import import_module
from types import SimpleNamespace

from django.test import SimpleTestCase


historical_user_display_name = import_module(
    "catalog.migrations.0003_backfill_catalog"
).historical_user_display_name


class CatalogBackfillMigrationTests(SimpleTestCase):
    def test_display_name_uses_fields_available_on_historical_user(self):
        user = SimpleNamespace(
            first_name="  Иван ",
            last_name=" Иванов  ",
            email="seller@example.com",
            username="seller",
        )

        self.assertEqual(historical_user_display_name(user, 42), "Иван Иванов")

    def test_display_name_has_stable_fallbacks(self):
        self.assertEqual(
            historical_user_display_name(
                SimpleNamespace(first_name="", last_name="", email="seller@example.com", username="seller"),
                42,
            ),
            "seller@example.com",
        )
        self.assertEqual(historical_user_display_name(SimpleNamespace(), 42), "Пользователь 42")
