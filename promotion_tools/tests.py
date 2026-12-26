from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from statistics_app.models import Statics
from workspaces.automation import record_automation_run
from workspaces.models import AutomationPolicy, Membership, Organization, Workspace

from .models import AutoBidderLog, AutoBidderRule
from .services import (
    AutobidderSafetyError,
    build_bid_payload,
    ensure_rule_budget_available,
    monitor_autobidder_budget,
    prepare_autobidder_run,
    update_autobidder_rule,
)
from .tasks import execute_autobidder_rollback


User = get_user_model()


class AutobidderSafetyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="autobid-owner", password="test-password")
        UserProfile.objects.create(user=self.user, subscription_plan="advanced")
        Subscription.objects.create(
            user=self.user,
            plan="advanced",
            is_active=True,
            end_date=timezone.now() + timedelta(days=30),
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Demo autobidder",
            wb_api_token="demo-wb-token-autobidder",
            articul_numbers=["1001", "1002"],
        )
        organization = Organization.objects.create(owner=self.user, name="Autobid org")
        self.workspace = Workspace.objects.create(organization=organization, name="Main", slug="autobid-main")
        Membership.objects.create(workspace=self.workspace, user=self.user, role="owner")
        self.cabinet = MarketplaceCabinet.objects.create(
            workspace=self.workspace,
            token=self.token,
            name="Demo cabinet",
            status="ready",
        )
        self.rule = AutoBidderRule.objects.create(
            user=self.user,
            token=self.token,
            campaign_ids=["501", "502"],
            article_ids=["1001", "1002"],
        )
        self.policy = AutomationPolicy.objects.create(
            workspace=self.workspace,
            cabinet=self.cabinet,
            automation_type="autobidder",
        )

    def stat(self, article, *, date=None, **values):
        return Statics.objects.create(
            user=self.user,
            token=self.token,
            token_name=self.token.token_name,
            date=date or timezone.localdate(),
            article_number_WB=article,
            article_number_seller=article,
            product_name=f"Product {article}",
            **values,
        )

    def test_payload_keeps_campaign_specific_decisions_separate(self):
        payload = build_bid_payload(
            self.rule,
            [
                {"campaign_id": "501", "article_id": "1001", "new_bid": 200},
                {"campaign_id": "502", "article_id": "1002", "new_bid": 300},
            ],
        )

        self.assertEqual(
            payload,
            {
                "bids": [
                    {"advert_id": 501, "nm_bids": [{"nm_id": 1001, "bid_kopecks": 20000, "placement": "search"}]},
                    {"advert_id": 502, "nm_bids": [{"nm_id": 1002, "bid_kopecks": 30000, "placement": "search"}]},
                ]
            },
        )

    def test_payload_preserves_fractional_rubles_and_placement(self):
        self.rule.placement = "recommendations"

        payload = build_bid_payload(
            self.rule,
            [{"campaign_id": "501", "article_id": "1001", "new_bid": Decimal("187.55")}],
        )

        self.assertEqual(
            payload["bids"][0]["nm_bids"][0],
            {"nm_id": 1001, "bid_kopecks": 18755, "placement": "recommendations"},
        )

    def test_enabled_rule_requires_budget_campaigns_and_articles(self):
        with self.assertRaisesRegex(ValueError, "дневной бюджет"):
            update_autobidder_rule(
                self.rule,
                {
                    "is_enabled": True,
                    "campaign_ids": ["501"],
                    "article_ids": ["1001"],
                    "daily_budget": 0,
                },
            )

        self.rule.refresh_from_db()
        self.assertFalse(self.rule.is_enabled)

    def test_preview_uses_latest_actual_demo_bid_instead_of_minimum(self):
        self.rule.campaign_ids = ["501"]
        self.rule.article_ids = ["1001"]
        self.rule.strategy = "growth"
        self.rule.daily_budget = Decimal("1000.00")
        self.rule.bid_step = Decimal("12.50")
        self.rule.save()
        self.stat(
            "1001",
            date=timezone.localdate() - timedelta(days=1),
            views_PK=1000,
            clicks_PK=20,
            orders_num_PK=2,
            adv_expenses=200,
        )
        AutoBidderLog.objects.create(
            user=self.user,
            token=self.token,
            rule=self.rule,
            campaign_id="501",
            article_id="1001",
            old_bid=Decimal("175.00"),
            new_bid=Decimal("187.50"),
            status="sent",
        )

        prepared = prepare_autobidder_run(self.rule)

        decision = prepared["decisions"][0]
        self.assertEqual(decision["old_bid"], Decimal("187.50"))
        self.assertEqual(decision["new_bid"], Decimal("200.00"))
        self.assertEqual(decision["metrics"]["bid_source"], "wb_campaign_sku")

    def test_missing_current_bid_is_blocked_and_never_enters_payload(self):
        self.rule.campaign_ids = ["501"]
        self.rule.article_ids = ["1001"]
        self.rule.daily_budget = Decimal("1000.00")
        self.rule.save()
        self.stat(
            "1001",
            date=timezone.localdate() - timedelta(days=1),
            views_PK=100,
            clicks_PK=5,
            orders_num_PK=1,
            adv_expenses=50,
        )

        with patch("promotion_tools.services.fetch_campaign_states", return_value={"501": {"status": 9, "bids": {}}}):
            prepared = prepare_autobidder_run(self.rule)

        self.assertFalse(prepared["decisions"][0]["actionable"])
        self.assertEqual(build_bid_payload(self.rule, prepared["decisions"]), {"bids": []})

    def test_budget_guard_pauses_campaigns_at_protective_threshold(self):
        self.rule.campaign_ids = ["501", "502"]
        self.rule.article_ids = ["1001"]
        self.rule.daily_budget = Decimal("1000.00")
        self.rule.budget_stop_percent = Decimal("95.00")
        self.rule.is_enabled = True
        self.rule.save()
        self.stat("1001", adv_expenses=Decimal("950.00"))

        result = monitor_autobidder_budget(self.rule)

        self.assertEqual(result["status"], "budget_paused")
        self.assertEqual(result["budget"]["threshold"], Decimal("950.00"))
        self.assertEqual(result["paused_campaign_ids"], ["501", "502"])
        self.rule.refresh_from_db()
        self.assertEqual(self.rule.budget_paused_campaign_ids, ["501", "502"])
        self.assertEqual(self.rule.budget_paused_on, timezone.localdate())
        self.assertEqual(AutoBidderLog.objects.filter(rule=self.rule, status="budget_paused").count(), 2)

        second_result = monitor_autobidder_budget(self.rule)

        self.assertEqual(second_result["paused_campaign_ids"], [])
        self.assertEqual(AutoBidderLog.objects.filter(rule=self.rule, status="budget_paused").count(), 2)

    def test_budget_blocker_pauses_before_raising(self):
        self.rule.campaign_ids = ["501"]
        self.rule.article_ids = ["1001"]
        self.rule.daily_budget = Decimal("1000.00")
        self.rule.budget_stop_percent = Decimal("95.00")
        self.rule.save()
        prepared = {
            "budget": {
                "spent": Decimal("960.00"),
                "threshold": Decimal("950.00"),
                "limit_reached": True,
            }
        }

        with self.assertRaises(AutobidderSafetyError) as raised:
            ensure_rule_budget_available(self.rule, prepared)

        self.assertEqual(raised.exception.code, "daily_budget_exceeded")
        self.rule.refresh_from_db()
        self.assertEqual(self.rule.budget_paused_campaign_ids, ["501"])

    def test_demo_run_can_be_rolled_back_and_is_audited(self):
        run = record_automation_run(
            self.policy,
            actor=self.user,
            entity_id="501:1001:search",
            before={"bid": 150, "campaign_id": "501", "article_id": "1001", "placement": "search"},
            after={"bid": 200, "campaign_id": "501", "article_id": "1001", "placement": "search"},
            status="applied",
            can_rollback=True,
        )

        result = execute_autobidder_rollback.run(run.id, self.user.id)

        self.assertTrue(result["success"])
        run.refresh_from_db()
        self.assertFalse(run.can_rollback)
        self.assertTrue(run.rollbacks.filter(status="rolled_back").exists())
        self.assertTrue(
            AutoBidderLog.objects.filter(
                rule=self.rule,
                article_id="1001",
                campaign_id="501",
                old_bid=200,
                new_bid=150,
                status="applied",
            ).exists()
        )

    def test_rollback_stops_when_a_newer_applied_run_exists(self):
        original = record_automation_run(
            self.policy,
            actor=self.user,
            entity_id="1001",
            before={"bid": 150, "campaign_id": "501"},
            after={"bid": 200, "campaign_id": "501"},
            status="applied",
            can_rollback=True,
        )
        record_automation_run(
            self.policy,
            actor=self.user,
            entity_id="1001",
            before={"bid": 200, "campaign_id": "501"},
            after={"bid": 250, "campaign_id": "501"},
            status="applied",
            can_rollback=True,
        )

        result = execute_autobidder_rollback.run(original.id, self.user.id)

        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "state_changed")
        original.refresh_from_db()
        self.assertTrue(original.can_rollback)
