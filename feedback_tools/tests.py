import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken

from .models import AutoReplyRule
from .services import process_rule, serialize_rule


User = get_user_model()


class AutoReplyTariffLimitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="auto-reply-tariff",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=self.user, subscription_plan="trial")
        Subscription.objects.create(
            user=self.user,
            plan="trial",
            is_active=True,
            end_date=timezone.now() + timedelta(days=7),
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Demo",
            wb_api_token="demo-wb-token-tariff",
            articul_numbers=[str(value) for value in range(1, 102)],
        )
        self.rule = AutoReplyRule.objects.create(
            user=self.user,
            token=self.token,
            ratings=[5],
            common_pool=["Спасибо за отзыв!"],
            daily_limit=30,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_preview_does_not_save_or_send(self):
        from .models import FeedbackReplyLog
        before = AutoReplyRule.objects.values().get(pk=self.rule.pk)
        for _ in range(2):
            response = self.client.post("/api/frontend/tools/feedback/run/", {
                "token_id": self.token.pk, "dry_run": True,
                "draft": {"common_pool": ["Проверка"], "daily_limit": 4, "is_enabled": True},
            }, format="json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["rule"]["daily_limit"], 4)
            self.assertEqual(AutoReplyRule.objects.values().get(pk=self.rule.pk), before)
            self.assertFalse(FeedbackReplyLog.objects.exists())

    def test_rule_reports_sku_limit_instead_of_monthly_reply_limit(self):
        payload = serialize_rule(self.rule)

        self.assertEqual(payload["sku_limit"], 100)
        self.assertEqual(payload["token_article_count"], 101)
        self.assertEqual(payload["article_pool_limit"], 100)
        self.assertTrue(payload["article_pool_limited_by_plan"])
        self.assertNotIn("monthly_limit", payload)

    def test_processing_uses_only_skus_available_on_the_plan(self):
        self.rule.article_pools = {"101": ["Ответ для недоступного товара"]}
        self.rule.save(update_fields=["article_pools"])

        result = process_rule(self.rule, dry_run=True)

        self.assertEqual(result["sku_limit"], 100)
        self.assertEqual(result["eligible_skus"], 100)
        self.assertFalse(any(item.get("nm_id") == "101" for item in result["items"]))

    def test_api_rejects_more_article_pools_than_token_articles(self):
        self.token.articul_numbers = ["101", "102"]
        self.token.save(update_fields=["articul_numbers"])
        response = self.client.post(
            "/api/frontend/tools/feedback/rules/",
            data=json.dumps(
                {
                    "token_id": self.token.id,
                    "article_pools": {
                        "101": ["Ответ 1"],
                        "102": ["Ответ 2"],
                        "103": ["Ответ 3"],
                    },
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "article_pool_limit")
        self.assertEqual(response.json()["article_pool_limit"], 2)
        self.rule.refresh_from_db()
        self.assertEqual(self.rule.article_pools, {})

    def test_api_allows_one_pool_for_every_token_article(self):
        self.token.articul_numbers = ["101", "102"]
        self.token.save(update_fields=["articul_numbers"])
        response = self.client.post(
            "/api/frontend/tools/feedback/rules/",
            data=json.dumps(
                {
                    "token_id": self.token.id,
                    "article_pools": {
                        "101": ["Ответ 1"],
                        "102": ["Ответ 2"],
                    },
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["rule"]["article_pool_limit"], 2)
        self.rule.refresh_from_db()
        self.assertEqual(set(self.rule.article_pools), {"101", "102"})
