from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, User, UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from price_tools.models import RepricerArticleRule, RepricerRule
from price_tools.services import get_or_create_repricer_rule, run_repricer_rule, update_repricer_rule
from promotion_tools.models import AutoBidderRule
from promotion_tools.services import get_or_create_autobidder_rule
from workspaces.models import AutomationRun


class TemporaryRuleTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="local-preview")
        UserProfile.objects.create(user=self.owner)
        Subscription.objects.create(user=self.owner, plan="advanced", is_active=True,
                                    end_date=timezone.now() + timedelta(days=30))
        self.token = UserWBToken.objects.create(user=self.owner, token_name="test",
            wb_api_token="local-opaque-fixture", token_type="basic", token_permissions=["Продвижение", "Цены и скидки"],
            articul_numbers=["101"], initial_sync_status="completed")
        sync_token_catalog(self.token)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    @patch("promotion_tools.services.send_bid_updates")
    @patch("promotion_tools.services.prepare_autobidder_run", return_value={"decisions": []})
    def test_autobidder_repeated_draft_does_not_activate_schedule_or_send(self, prepare, send):
        rule = get_or_create_autobidder_rule(self.owner, self.token)
        before = AutoBidderRule.objects.values().get(pk=rule.pk)
        for _ in range(2):
            response = self.client.post("/api/frontend/tools/autobidder/run/", {
                "token_id": self.token.pk, "dry_run": True,
                "draft": {"name": "temporary", "daily_budget": "800", "campaign_ids": ["201"],
                          "article_ids": ["101"], "is_enabled": True},
            }, format="json")
            self.assertEqual(response.status_code, 200, response.json().get("error"))
            self.assertEqual(prepare.call_args.args[0].name, "temporary")
            self.assertEqual(AutoBidderRule.objects.values().get(pk=rule.pk), before)
            self.assertFalse(AutomationRun.objects.exists())
        send.assert_not_called()

    @patch("price_tools.services.upload_reprice_task")
    def test_repricer_validates_without_mutating_rule_or_items(self, upload):
        rule = get_or_create_repricer_rule(self.owner, self.token)
        before = RepricerRule.objects.values().get(pk=rule.pk)
        items = list(RepricerArticleRule.objects.filter(rule=rule).values())
        draft = update_repricer_rule(rule, {
            "name": "temporary", "is_enabled": True,
            "articles": [{"article_id": "101", "min_price": 500, "max_price": 600,
                          "is_enabled": True, "strategy": "raise_to_max"}],
        }, persist=False)
        self.assertEqual(draft.name, "temporary")
        self.assertTrue(draft._preview_articles[0].is_enabled)
        with patch("price_tools.services.fetch_rule_quotes", return_value=([], "wb_prices_api", "")):
            run_repricer_rule(draft, dry_run=True)
        with self.assertRaises(ValidationError):
            run_repricer_rule(draft, dry_run=False)
        self.assertEqual(RepricerRule.objects.values().get(pk=rule.pk), before)
        self.assertEqual(list(RepricerArticleRule.objects.filter(rule=rule).values()), items)
        upload.assert_not_called()

