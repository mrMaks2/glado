from datetime import timedelta
from decimal import Decimal
from secrets import token_urlsafe

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from statistics_app.models import Statics
from unit_economics.models import ProductCost


class DashboardRollupTests(TestCase):
    url = "/api/frontend/dashboard/"

    def setUp(self):
        self.owner = User.objects.create_user(username="rollup-owner", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.end = timezone.localdate() - timedelta(days=1)
        self.tokens = []
        for number in range(2):
            token = UserWBToken.objects.create(
                user=self.owner, wb_api_token=token_urlsafe(), token_name=f"Demo {number}",
                articul_numbers=["101", "102"],
            )
            self.tokens.append(token)
            sync_token_catalog(token)
            for sku in token.articul_numbers:
                Statics.objects.bulk_create([
                    Statics(
                        user=self.owner, token=token, article_number_WB=sku,
                        product_name="Card " + sku, date=self.end - timedelta(days=offset),
                        total_num_orders=number + 1, total_sum_orders=100, buyouts_num=1,
                        buyouts_sum=100, adv_expenses=10, ad_spend_source="wb_campaign_sku",
                    )
                    for offset in range(4)
                ])

    def dashboard(self, **filters):
        response = self.client.get(self.url, {"period": 2, **filters})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_two_stat_queries_include_both_periods_and_unfiltered_totals(self):
        with CaptureQueriesContext(connection) as queries:
            data = self.dashboard(q="102", sort="orders")
        reads = [q for q in queries if 'FROM "statistics_app_statics"' in q["sql"]]
        self.assertLessEqual(len(reads), 2)
        self.assertEqual(data["kpis"]["orders"]["value"], 12)
        self.assertEqual(data["kpis"]["orders"]["previous"], 12)
        self.assertEqual(data["kpis"]["ad_spend"]["quality"], "actual")
        self.assertEqual([x["orders"] for x in data["chart"]], [6, 6])
        self.assertEqual([x["orders"] for x in data["products"]], [4, 2])
        self.assertEqual(data["coverage"]["current"]["observed"], 8)
        self.assertEqual(data["pagination"]["total"], 2)
        empty = self.dashboard(q="nothing matching")
        self.assertEqual(empty["products"], [])
        self.assertEqual(empty["kpis"], data["kpis"])

    def test_missing_values_duplicate_and_zero_are_distinct(self):
        current = Statics.objects.filter(token=self.tokens[0], article_number_WB="101", date=self.end)
        current.update(total_num_orders=0, adv_expenses=None)
        data = self.dashboard()
        self.assertEqual(data["chart"][-1]["orders"], 5)
        self.assertIsNone(data["chart"][-1]["ad_spend"])
        self.assertTrue(data["coverage"]["current"]["complete"])
        current.update(total_num_orders=None)
        data = self.dashboard()
        self.assertIsNone(data["chart"][-1]["orders"])
        self.assertIsNone(data["kpis"]["orders"]["value"])
        self.assertEqual(data["coverage"]["current"]["reason"], "missing_field")
        other = User.objects.create_user(username="rollup-moved")
        current.update(total_num_orders=1, user=other)
        self.assertTrue(self.dashboard()["coverage"]["current"]["complete"])
        Statics.objects.create(
            user=self.owner, token=self.tokens[0], article_number_WB="101",
            date=self.end, total_num_orders=2,
        )
        self.assertEqual(self.dashboard()["coverage"]["current"]["reason"], "duplicate")

    def test_ad_spend_and_missing_values_in_previous_period(self):
        Statics.objects.filter(
            token=self.tokens[0], article_number_WB="101", date=self.end - timedelta(days=3)
        ).update(total_sum_orders=None, total_num_orders=None)
        data = self.dashboard()
        self.assertIsNone(data["kpis"]["revenue"]["previous"])
        self.assertIsNone(data["kpis"]["orders"]["change"])
        self.assertEqual(data["coverage"]["previous"]["reason"], "missing_field")
        self.assertEqual(data["kpis"]["ad_spend"]["previous"], 80)

    def test_sorting_and_alerts_do_not_depend_on_the_visible_page(self):
        first = self.tokens[0]
        Statics.objects.filter(token=first, article_number_WB="101").update(
            total_basket=2, adv_expenses=30, total_clicks=20
        )
        data = self.dashboard(sort="cr", direction="asc")
        top = data["products"][0]
        self.assertEqual((top["token_id"], top["article_id"]), (first.pk, "101"))
        self.assertEqual((top["cr"], top["clicks"], top["baskets"]), (50, 40, 4))
        self.assertEqual(top["drr"], 30)
        self.assertEqual(top["ad_spend_sources"], ["wb_campaign_sku"])
        self.assertIn("cost", top["missing_inputs"])
        filtered = self.dashboard(q="102")
        self.assertEqual(data["attention"], filtered["attention"])
        self.assertTrue(any(x.get("article_id") == "101" for x in filtered["attention"]))

    def test_cost_version_and_updated_rows_are_visible_immediately(self):
        first = self.tokens[0]
        scope = {"token_id": first.pk, "article_id": "101"}
        self.assertIsNone(self.dashboard(**scope)["kpis"]["profit"]["value"])
        for start, amount in ((self.end - timedelta(days=5), 10), (self.end, 60)):
            ProductCost.objects.create(
                user=self.owner, token=first, article_number="101",
                effective_from=start, cost_price=Decimal(amount), tax_rate=0,
            )
        data = self.dashboard(**scope)
        self.assertEqual(data["kpis"]["profit"]["previous"], 160)
        self.assertEqual(data["kpis"]["profit"]["value"], 110)
        self.assertEqual(data["products"][0]["profit"], 110)
        Statics.objects.filter(token=first, date=self.end, article_number_WB="101").update(
            buyouts_sum=115
        )
        self.assertEqual(self.dashboard(**scope)["kpis"]["profit"]["value"], 125)

