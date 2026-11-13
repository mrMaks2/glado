from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase

from .services import build_price_upload_payload, decide_reprice


class RepricerEconomicsTests(SimpleTestCase):
    def decision(self, **overrides):
        values = dict(
            strategy="target_margin",
            min_price=Decimal("600"),
            max_price=Decimal("650"),
            max_change_percent=Decimal("10"),
            target_margin=Decimal("20"),
            minimum_profit=Decimal("100"),
            keep_discount=False,
            include_ad_cost=False,
            price_step=Decimal("10"),
        )
        values.update(overrides)
        row = {
            "article": "101",
            "seller_discounted_price": "700",
            "seller_base_price": "700",
            "seller_discount": "0",
            "seller_price_verified": True,
        }
        costs = {
            "101": {
                "direct_cost": Decimal("500"),
                "wb_cost": Decimal("50"),
                "tax_rate": Decimal("6"),
                "commission_rate": Decimal("20"),
            }
        }
        return decide_reprice(row, SimpleNamespace(**values), costs)

    def test_reported_conflict_is_blocked_and_cannot_be_uploaded(self):
        result = self.decision()
        self.assertEqual(result["status"], "skipped")
        self.assertIn("incompatible", result["decision"])
        self.assertEqual(build_price_upload_payload([result]), {"data": []})

    def test_step_limit_cannot_be_overridden_by_price_corridor(self):
        result = self.decision(
            strategy="corridor", min_price=Decimal("900"), max_price=Decimal("1000")
        )
        self.assertEqual(result["status"], "skipped")

    def test_profit_floor_applies_to_corridor_strategy(self):
        self.assertEqual(self.decision(strategy="corridor")["status"], "skipped")

    def test_requested_ad_cost_cannot_be_silently_replaced_with_zero(self):
        result = self.decision(
            include_ad_cost=True,
            max_price=Decimal("1200"),
            max_change_percent=Decimal("80"),
        )
        self.assertEqual(result["status"], "skipped")
        self.assertIsNone(result["metrics"]["ad_cost"])

    def test_feasible_price_preserves_profit_and_matches_actual_payload(self):
        result = self.decision(
            max_price=Decimal("1200"),
            max_change_percent=Decimal("80"),
            keep_discount=True,
        )
        self.assertEqual(result["status"], "preview")
        payload = build_price_upload_payload([result])["data"][0]
        effective_price = Decimal(payload["price"]) * (
            1 - Decimal(payload["discount"]) / 100
        )
        self.assertEqual(result["new_price"], effective_price)
        self.assertGreaterEqual(effective_price * Decimal(".74") - 550, 100)

    def test_fractional_discount_is_checked_after_rounding(self):
        rule = SimpleNamespace(
            strategy="raise_to_max",
            min_price=Decimal("90"),
            max_price=Decimal("100.10"),
            max_change_percent=Decimal("80"),
            target_margin=Decimal("20"),
            minimum_profit=Decimal("0"),
            keep_discount=True,
            include_ad_cost=False,
            price_step=Decimal("1"),
        )
        row = {
            "article": "101",
            "seller_discounted_price": "100",
            "seller_base_price": "120",
            "seller_discount": "16.67",
            "seller_price_verified": True,
        }
        result = decide_reprice(row, rule, {})
        self.assertLessEqual(result["new_price"], rule.max_price)
        if result["status"] == "preview":
            payload = build_price_upload_payload([result])["data"][0]
            self.assertEqual(
                result["new_price"],
                Decimal(payload["price"]) * (1 - Decimal(payload["discount"]) / 100),
            )
