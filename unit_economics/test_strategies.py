from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import record_stock_snapshots, sync_token_catalog
from statistics_app.models import Statics
from .models import ProductCost, ProductStrategy
from .strategies import CommercialGuard


class SharedCommercialStrategyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="strategy-owner", email="strategy@example.test"
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Strategy",
            wb_api_token="demo-wb-token-strategy",
            articul_numbers=["101"],
        )
        cabinet = sync_token_catalog(self.token)
        self.product = cabinet.cabinet_products.get(product__external_id="101")
        self.snapshot = ProductSnapshot.objects.create(
            cabinet_product=self.product, stock=25, captured_at=timezone.now()
        )
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            cost_price=10,
            tax_rate=6,
            wb_commission_rate=20,
        )
        self.policy = ProductStrategy.objects.create(
            token=self.token,
            article_number="101",
            minimum_profit=20,
            daily_demand=5,
            next_supply_date=timezone.localdate() + timedelta(days=12),
        )
        for day in range(1, 15):
            Statics.objects.create(
                user=self.user,
                token=self.token,
                date=timezone.localdate() - timedelta(days=day),
                article_number_WB="101",
                total_num_orders=5,
                total_sum_orders=1000,
                buyouts_num=5,
                buyouts_sum=1000,
                adv_expenses=100,
                ad_spend_source="wb_campaign_sku",
            )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def price(self):
        return {
            "article_id": "101",
            "old_price": 700,
            "new_price": 650,
            "old_base_price": 700,
            "new_base_price": 650,
            "old_discount": 0,
            "discount": 0,
            "status": "preview",
            "metrics": {},
        }

    def bid(self):
        return {
            "article_id": "101",
            "old_bid": 100,
            "new_bid": 110,
            "actionable": True,
            "metrics": {},
        }

    def test_stock_deficit_blocks_both_lower_price_and_higher_bid(self):
        guard = CommercialGuard(self.token)
        price = guard.apply([self.price()], "repricer")[0]
        bid = guard.apply([self.bid()], "autobidder")[0]
        self.assertEqual(price["status"], "skipped")
        self.assertEqual(price["new_price"], 700)
        self.assertFalse(bid["actionable"])
        self.assertEqual(bid["new_bid"], 100)

    def test_stock_report_populates_guard_without_including_transit(self):
        record_stock_snapshots(
            self.token,
            [
                {"nmId": 101, "quantity": 12, "quantityFull": 100},
                {"nmId": 101, "quantity": 13, "quantityFull": 200},
            ],
        )
        context = CommercialGuard(self.token).contexts["101"]
        self.assertEqual(context["stock"], 25)

    def test_missing_stock_rows_do_not_overwrite_known_stock_with_zero(self):
        self.assertEqual(record_stock_snapshots(self.token, [{"nmId": 101}]), 0)

    def test_guard_rechecks_latest_stock_and_allows_feasible_plan(self):
        ProductSnapshot.objects.filter(pk=self.snapshot.pk).update(stock=1000)
        guard = CommercialGuard(self.token)
        self.assertEqual(
            guard.apply([self.price()], "repricer")[0]["status"], "preview"
        )
        self.assertTrue(guard.apply([self.bid()], "autobidder")[0]["actionable"])

    def test_stale_stock_blocks_increasing_demand(self):
        ProductSnapshot.objects.filter(pk=self.snapshot.pk).update(
            stock=1000, captured_at=timezone.now() - timedelta(days=3)
        )
        self.assertFalse(
            CommercialGuard(self.token).apply([self.bid()], "autobidder")[0][
                "actionable"
            ]
        )

    def test_unconfigured_strategy_preserves_existing_behavior(self):
        self.policy.delete()
        self.assertTrue(
            CommercialGuard(self.token).apply([self.bid()], "autobidder")[0][
                "actionable"
            ]
        )

    def test_strategy_api_validates_supply_date_and_saves_shared_policy(self):
        response = self.client.post(
            "/api/frontend/tools/unit-economics/strategies/",
            {
                "token_id": self.token.id,
                "article_number": "101",
                "minimum_profit": "100",
                "next_supply_date": (
                    timezone.localdate() + timedelta(days=10)
                ).isoformat(),
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.minimum_profit, Decimal("100"))
        invalid = self.client.post(
            "/api/frontend/tools/unit-economics/strategies/",
            {
                "token_id": self.token.id,
                "article_number": "101",
                "next_supply_date": "invalid",
            },
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)

    def test_purchase_api_checks_cabinet_and_exports_the_same_quantities(self):
        payload = {
            "token_id": self.token.id,
            "budget": 2500,
            "products": [
                {
                    "article": "101",
                    "stock": 0,
                    "daily_demand": 5,
                    "purchase_cost": 100,
                    "pack_size": 12,
                    "minimum_order": 20,
                }
            ],
        }
        response = self.client.post(
            "/api/frontend/leftovers/purchase-plan/", payload, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["plan"]["rows"][0]["quantity"], 24)
        csv = self.client.post(
            "/api/frontend/leftovers/purchase-plan/",
            {**payload, "export": "csv"},
            format="json",
        )
        self.assertEqual(csv.status_code, 200)
        self.assertIn("101;24;100;2400", csv.content.decode("utf-8"))
        payload["products"][0]["article"] = "999"
        self.assertEqual(
            self.client.post(
                "/api/frontend/leftovers/purchase-plan/", payload, format="json"
            ).status_code,
            400,
        )
