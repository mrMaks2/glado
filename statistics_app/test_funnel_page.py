from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from api_tokens.models import UserWBToken
from .models import Statics


class FunnelPageTests(TestCase):
    def setUp(self):
        user = User.objects.create_superuser(username="annual", password="test-pass", email="annual@example.test")
        token = UserWBToken.objects.create(user=user, token_name="Annual", wb_api_token="local-test")
        self.client = APIClient()
        self.client.force_authenticate(user=user)
        today = timezone.localdate() - timedelta(days=1)
        previous = today - timedelta(days=1)
        self.payload = {"token": str(token.pk), "date_start": str(today), "date_end": str(today),
                        "date_start_2": str(previous)}
        Statics.objects.bulk_create([
            Statics(user=user, token=token, date=day, article_number_WB=str(10000 + n), product_name="Test",
                    total_num_orders=1, total_sum_orders=150, buyouts_num=1, buyouts_sum=100,
                    adv_expenses=None if n == 500 else 5)
            for day in (today, previous) for n in range(501) if not (day == previous and n == 150)
        ])

    def test_comparison_preserves_gaps_and_totals(self):
        response = self.client.post("/api/frontend/statistics/", {**self.payload, "page": 2}, format="json")
        self.assertEqual(response.status_code, 200, response.content[:200])
        result = response.json()["result"]
        main, other = result["stats_data"], result["stats_data_2"]
        self.assertEqual(main["page"], {"number": 2, "pages": 4, "first": 151, "last": 300, "total": 501})
        self.assertEqual(main["totals"]["all"]["orders_count"], 501)
        self.assertIsNone(main["totals"]["all"]["ad_cost"])
        self.assertEqual(other["totals"]["all"]["orders_count"], 500)
        self.assertIsInstance(other["articles_count"], int)
        self.assertEqual(other["page"]["number"], 2)
        self.assertFalse(other["data_quality"]["period_complete"])
        self.assertTrue(main["data_quality"]["period_complete"])
        primary = set(main["daily_stats"][self.payload["date_start"]])
        comparison = set(other["daily_stats"][self.payload["date_start_2"]])
        self.assertEqual(len(primary), 150)
        self.assertEqual(comparison, primary - {"10150"})

    def test_page_validation_and_last_page(self):
        for page in [0, -1, "1.5", True]:
            response = self.client.post("/api/frontend/statistics/", {**self.payload, "page": page}, format="json")
            self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/frontend/statistics/", {**self.payload, "page": 999}, format="json")
        self.assertEqual(response.json()["result"]["stats_data"]["page"]["number"], 4)
