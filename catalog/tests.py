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


class CatalogMoneyTests(SimpleTestCase):
    def test_buyout_revenue_in_snapshot_keeps_kopecks_and_null(self):
        from unittest.mock import patch
        from decimal import Decimal
        from catalog.services import _latest_statistics_detail
        import json
        with patch("statistics_app.models.Statics.objects.filter") as query:
            for amount, expected in [(Decimal("12.34"), "12.34"), (Decimal("0.00"), "0.00"), (None, None)]:
                from collections import defaultdict
                query.return_value.order_by.return_value.values.return_value.first.return_value = defaultdict(
                    lambda: None, {"buyouts_sum": amount})
                detail = _latest_statistics_detail(None, "10428")
                decoded = json.loads(json.dumps(detail["metrics"]))
                self.assertEqual(decoded["buyout_revenue"], expected)
