from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from statistics_app.models import Statics

from .models import ProductCost


User = get_user_model()


class UnitEconomicsDataQualityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="unit-owner", password="test-password")
        UserProfile.objects.create(user=self.user, subscription_plan="advanced")
        Subscription.objects.create(
            user=self.user,
            plan="advanced",
            is_active=True,
            end_date=timezone.now() + timedelta(days=30),
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Unit cabinet",
            wb_api_token="demo-wb-token-unit",
            articul_numbers=["1001", "1002"],
        )
        sync_token_catalog(self.token, ["1001", "1002"])
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def stat(self, article, **values):
        return Statics.objects.create(
            user=self.user,
            token=self.token,
            token_name=self.token.token_name,
            date=timezone.localdate(),
            article_number_WB=article,
            article_number_seller=article,
            product_name=f"Product {article}",
            **values,
        )

    def test_real_zero_is_preserved_but_missing_input_stays_missing(self):
        self.stat(
            "1001",
            total_num_orders=0,
            total_sum_orders=0,
            buyouts_num=0,
            buyouts_sum=0,
            adv_expenses=0,
        )
        self.stat("1002")
        ProductCost.objects.create(
            user=self.user,
            article_number="1001",
            cost_price=Decimal("10"),
            packaging_cost=Decimal("0"),
            other_cost=Decimal("0"),
            tax_rate=Decimal("6"),
        )

        response = self.client.post(
            "/api/frontend/tools/unit-economics/summary/",
            {
                "token_id": self.token.id,
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        rows = {row["article"]: row for row in response.json()["rows"]}
        self.assertEqual(rows["1001"]["profit"], 0.0)
        self.assertIsNone(rows["1001"]["margin"])
        self.assertIsNone(rows["1002"]["profit"])
        self.assertEqual(rows["1002"]["data_quality"], "missing")
        self.assertIsNone(response.json()["summary"]["profit"])

    def test_extended_wb_expenses_are_itemized_and_reduce_profit(self):
        self.stat(
            "1001",
            total_num_orders=12,
            total_sum_orders=1200,
            buyouts_num=10,
            buyouts_sum=1000,
            adv_expenses=50,
        )
        ProductCost.objects.create(
            user=self.user,
            article_number="1001",
            cost_price=Decimal("20"),
            packaging_cost=Decimal("2"),
            other_cost=Decimal("3"),
            tax_rate=Decimal("6"),
            wb_commission_rate=Decimal("15"),
            logistics_cost=Decimal("5"),
            storage_cost=Decimal("1"),
            penalty_cost=Decimal("2"),
            paid_acceptance_cost=Decimal("3"),
        )

        response = self.client.post(
            "/api/frontend/tools/unit-economics/summary/",
            {
                "token_id": self.token.id,
                "articles": "1001",
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        row = response.json()["rows"][0]
        self.assertEqual(row["unit_cost"], 25.0)
        self.assertEqual(row["wb_unit_cost"], 11.0)
        self.assertEqual(row["full_unit_cost"], 36.0)
        self.assertEqual(row["cogs"], 250.0)
        self.assertEqual(row["tax"], 60.0)
        self.assertEqual(row["wb_commission"], 150.0)
        self.assertEqual(row["logistics"], 50.0)
        self.assertEqual(row["storage"], 10.0)
        self.assertEqual(row["penalties"], 20.0)
        self.assertEqual(row["paid_acceptance"], 30.0)
        self.assertEqual(row["wb_expenses"], 260.0)
        self.assertEqual(row["gross_profit"], 430.0)
        self.assertEqual(row["profit"], 380.0)
        self.assertEqual(row["margin"], 38.0)
        self.assertEqual(row["break_even_drr"], 43.0)
        self.assertEqual(response.json()["summary"]["wb_expenses"], 260.0)
        self.assertEqual(response.json()["summary"]["break_even_drr"], 43.0)

    def test_cost_api_persists_extended_fields_and_rejects_invalid_values(self):
        response = self.client.post(
            "/api/frontend/tools/unit-economics/costs/",
            {
                "costs": [
                    {
                        "article_number": "1001",
                        "cost_price": "100",
                        "tax_rate": "6",
                        "wb_commission_rate": "17.5",
                        "logistics_cost": "42.5",
                        "storage_cost": "3",
                        "penalty_cost": "1.5",
                        "paid_acceptance_cost": "7",
                    }
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        saved = response.json()["costs"][0]
        self.assertEqual(saved["wb_commission_rate"], 17.5)
        self.assertEqual(saved["logistics_cost"], 42.5)
        self.assertEqual(saved["paid_acceptance_cost"], 7.0)

        invalid_response = self.client.post(
            "/api/frontend/tools/unit-economics/costs/",
            {"costs": [{"article_number": "1002", "wb_commission_rate": "101"}]},
            format="json",
        )

        self.assertEqual(invalid_response.status_code, 400)
        self.assertIn("не может превышать", invalid_response.json()["error"])
        self.assertFalse(ProductCost.objects.filter(user=self.user, article_number="1002").exists())
