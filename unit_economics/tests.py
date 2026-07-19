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
