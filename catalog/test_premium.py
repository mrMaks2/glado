from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, User, UserProfile
from api_tokens.models import UserWBToken
from common.wb_api import WB_TOKEN_CATEGORY_BITS
from statistics_app.models import Statics

from .services import normalized_article_ids, sync_token_catalog


class PremiumCatalogTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="premium-local")
        UserProfile.objects.create(user=self.owner)
        self.sub = Subscription.objects.create(
            user=self.owner, plan="advanced", is_active=True,
            end_date=timezone.now() + timedelta(days=14),
        )
        self.source = [str(410000 + i) for i in range(2001)]
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def connect(self, index):
        return UserWBToken.objects.create(
            user=self.owner, token_name=f"Fixture {index}", wb_api_token=f"demo-wb-premium-{index}",
            articul_numbers=self.source, initial_sync_status="completed",
            token_permissions=list(WB_TOKEN_CATEGORY_BITS), token_type="basic", token_read_only=True,
        )

    def test_limit_applies_per_cabinet_including_search_and_reports(self):
        day = timezone.localdate() - timedelta(days=1)
        cabinets = []
        for i in range(5):
            token = self.connect(i)
            cabinets.append(sync_token_catalog(token))
            self.assertEqual(normalized_article_ids(token), self.source[:2000])
            for sku in self.source[-2:]:
                Statics.objects.create(user=self.owner, token=token, article_number_WB=sku,
                                       date=day, total_num_orders=i+1)
        self.assertEqual(sum(c.cabinet_products.filter(is_active=True).count() for c in cabinets), 10000)
        for i, cabinet in enumerate(cabinets):
            for sku, allowed in zip(self.source[-2:], (True, False)):
                params = {"q": sku, "token_id": cabinet.token_id}
                response = self.client.get("/api/frontend/articles/", params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual([x["article"] for x in response.json()["articles"]], [sku] if allowed else [])
                response = self.client.post("/api/frontend/statistics/", {
                    "article": sku, "token": str(cabinet.token_id), "date_start": str(day), "date_end": str(day)
                }, format="json")
                self.assertEqual(response.status_code, 200 if allowed else 404)
                if allowed:
                    self.assertEqual(response.json()["result"]["stats_data"]["totals"]["all"]["orders_count"], i+1)

    def test_reconcile_requires_recorded_truncation_and_is_idempotent(self):
        token = self.connect(1)
        with patch("catalog.services.plan_limit", return_value=1500):
            cabinet = sync_token_catalog(token)
        meta = cabinet.sync_states.get(entity_type="products")
        self.assertEqual(normalized_article_ids(token), self.source[:2000])
        meta.metadata["source_complete"] = False
        meta.save()
        self.assertEqual(normalized_article_ids(token), self.source[:1500])
        meta.metadata["source_complete"] = True
        meta.save()
        for apply, count, delta in [(False, 1500, 500), (True, 2000, 500), (True, 2000, 0)]:
            output = StringIO()
            call_command("reconcile_product_limits", apply=apply, stdout=output)
            self.assertIn(f"additional={delta}", output.getvalue())
            self.assertEqual(cabinet.cabinet_products.filter(is_active=True).count(), count)
        self.sub.legacy_limits_until = timezone.now() + timedelta(hours=1)
        self.sub.save(update_fields=["legacy_limits_until"])
        token.refresh_from_db()
        self.assertEqual(normalized_article_ids(token), self.source)
        self.sub.is_active = False
        self.sub.save(update_fields=["is_active"])
        token.refresh_from_db()
        self.assertEqual(normalized_article_ids(token), [])

