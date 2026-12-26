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


from django.test import TestCase


class StableCatalogTests(TestCase):
    def test_limit_survives_reordering_and_replaces_removed_goods(self):
        from unittest.mock import patch
        from accounts.models import User
        from api_tokens.models import UserWBToken
        from catalog.services import sync_token_catalog, normalized_article_ids
        user = User.objects.create_user(username="catalog-local")
        token = UserWBToken.objects.create(user=user, token_name="local", wb_api_token="local-test")
        with patch("catalog.services.plan_limit", return_value=2):
            for source, expected in (([3,1,2], ["3","1"]), ([2,1,3], ["3","1"]), ([2,1], ["1","2"])):
                sync_token_catalog(token, articles=source)
                token.refresh_from_db()
                self.assertEqual(normalized_article_ids(token), expected)
