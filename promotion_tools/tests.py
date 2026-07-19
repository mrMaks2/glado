from django.contrib.auth import get_user_model
from django.test import TestCase

from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from workspaces.automation import record_automation_run
from workspaces.models import AutomationPolicy, Membership, Organization, Workspace

from .models import AutoBidderLog, AutoBidderRule
from .services import build_bid_payload
from .tasks import execute_autobidder_rollback


User = get_user_model()


class AutobidderSafetyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="autobid-owner", password="test-password")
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

    def test_demo_run_can_be_rolled_back_and_is_audited(self):
        run = record_automation_run(
            self.policy,
            actor=self.user,
            entity_id="1001",
            before={"bid": 150, "campaign_id": "501"},
            after={"bid": 200, "campaign_id": "501"},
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
                status="sent",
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
