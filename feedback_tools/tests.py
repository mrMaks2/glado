from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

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

    def test_rule_reports_sku_limit_instead_of_monthly_reply_limit(self):
        payload = serialize_rule(self.rule)

        self.assertEqual(payload["sku_limit"], 100)
        self.assertNotIn("monthly_limit", payload)

    def test_processing_uses_only_skus_available_on_the_plan(self):
        self.rule.article_pools = {"101": ["Ответ для недоступного товара"]}
        self.rule.save(update_fields=["article_pools"])

        result = process_rule(self.rule, dry_run=True)

        self.assertEqual(result["sku_limit"], 100)
        self.assertEqual(result["eligible_skus"], 100)
        self.assertFalse(any(item.get("nm_id") == "101" for item in result["items"]))
