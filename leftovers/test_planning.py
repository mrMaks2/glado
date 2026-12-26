from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase
from .planning import build_purchase_plan


class PurchasePlanningTests(SimpleTestCase):
    def item(self, **changes):
        return {
            "article": "101",
            "stock": 20,
            "daily_demand": 5,
            "purchase_cost": 100,
            "lead_time_days": 10,
            "review_days": 10,
            "safety_days": 2,
            "pack_size": 12,
            "minimum_order": 20,
            **changes,
        }

    def test_lead_time_incoming_and_packs_are_included(self):
        plan = build_purchase_plan(
            [self.item(incoming=[{"eta": "2026-10-11", "quantity": 30}])],
            as_of=date(2026, 10, 10),
        )
        row = plan["rows"][0]
        self.assertEqual(row["required_quantity"], 60)
        self.assertEqual(row["amount"], Decimal("6000"))
        self.assertEqual(row["arrival_date"], date(2026, 10, 20))

    def test_budget_limits_without_violating_minimum_order_or_pack(self):
        plan = build_purchase_plan([self.item()], budget=2500, as_of=date(2026, 10, 10))
        self.assertEqual(plan["rows"][0]["quantity"], 24)
        self.assertLessEqual(plan["total_cost"], plan["budget"])
        self.assertEqual(plan["rows"][0]["unfunded_quantity"], 72)
        self.assertEqual(
            build_purchase_plan([self.item()], budget=1900)["rows"][0]["quantity"], 0
        )

    def test_late_incoming_does_not_hide_stockout_risk(self):
        plan = build_purchase_plan(
            [self.item(incoming=[{"eta": "2026-10-21", "quantity": 200}])],
            as_of=date(2026, 10, 10),
        )
        row = plan["rows"][0]
        self.assertEqual(row["required_quantity"], 0)
        self.assertTrue(row["stockout_before_arrival"])
        self.assertEqual(row["shortage_date"], date(2026, 10, 14))

    def test_negative_nonfinite_and_missing_inputs_are_rejected(self):
        for changes in (
            {"stock": -1},
            {"daily_demand": "NaN"},
            {"pack_size": 0},
            {"purchase_cost": None},
            {"stock": "0.5"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                build_purchase_plan([self.item(**changes)])

    def test_duplicates_cannot_double_order_the_same_product(self):
        with self.assertRaises(ValueError):
            build_purchase_plan([self.item(), self.item()])
