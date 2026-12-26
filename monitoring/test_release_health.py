from datetime import timedelta
from secrets import token_urlsafe

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.models import ExternalBudget
from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from payments.models import Payment
from statistics_app.models import HistorySync
from workspaces.models import AutomationPolicy, AutomationRun, Organization, Workspace

from .release_health import release_health


class ReleaseHealthTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.owner = get_user_model().objects.create_user(username="health-fixture")

    def test_budget_counts_reservations_in_current_month_and_ignores_disabled_cap(self):
        month = self.now.date().replace(day=1)
        ExternalBudget.objects.create(month=month, committed_kopecks=80, reserved_kopecks=20)
        ExternalBudget.objects.create(month=month - timedelta(days=1), committed_kopecks=999)
        for limit, expected in [(100, 1), (101, 0), (0, 0)]:
            self.assertEqual(release_health(self.now, limit)["glado_external_budget_exhausted"], expected)

    def test_metrics_endpoint_reports_all_four_release_signals(self):
        access = token_urlsafe(32)
        with self.settings(METRICS_TOKEN=access):
            response = self.client.get("/metrics/", secure=True, HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(response.status_code, 200)
        lines = response.content.decode().splitlines()
        for metric in (
            "glado_imports_overdue",
            "glado_external_budget_exhausted",
            "glado_possible_repeat_charges",
            "glado_automation_outcomes_unresolved",
        ):
            with self.subTest(metric=metric):
                self.assertEqual(lines.count(f"# TYPE {metric} gauge"), 1)
                self.assertEqual(lines.count(f"{metric} 0"), 1)

    def test_only_distinct_recent_bank_confirmations_are_flagged(self):
        def purchase(bank_id, **kwargs):
            return Payment.objects.create(
                user=self.owner, amount=1290, subscription_plan="beginner",
                tbank_payment_id=bank_id, status="succeeded", **kwargs,
            )

        def count():
            return release_health(timezone.now(), 0)["glado_possible_repeat_charges"]

        purchase("first")
        purchase("first")
        purchase("")
        purchase("previous", entitlement_applied_at=self.now - timedelta(hours=1))
        purchase("different", action="renew")
        self.assertEqual(count(), 0)
        second = purchase("second")
        self.assertEqual(count(), 1)
        second.status = "REFUNDED"
        second.save(update_fields=["status"])
        self.assertEqual(count(), 0)

    def test_scheduled_import_and_unresolved_outcome_have_independent_deadlines(self):
        token = UserWBToken.objects.create(user=self.owner, wb_api_token=token_urlsafe())
        org = Organization.objects.create(owner=self.owner, name="Test")
        workspace = Workspace.objects.create(organization=org, name="Test", slug="test")
        cabinet = MarketplaceCabinet.objects.create(workspace=workspace, token=token, name="Test")
        policy = AutomationPolicy.objects.create(
            workspace=workspace, cabinet=cabinet, automation_type="autobidder"
        )
        AutomationRun.objects.create(policy=policy, status="pending")
        HistorySync.objects.create(
            token=token, credential="local", requested=1, articles=["1"], start=self.now.date(),
            end=self.now.date(), due=self.now + timedelta(minutes=30), started=self.now,
        )

        def check(minutes, imports, pending):
            gauges = release_health(self.now + timedelta(minutes=minutes), 0)
            self.assertEqual(gauges["glado_imports_overdue"], imports)
            self.assertEqual(gauges["glado_automation_outcomes_unresolved"], pending)

        check(29, 0, 0)
        check(44, 0, 1)
        check(45, 1, 1)
        AutomationRun.objects.filter(policy=policy).update(status="applied")
        HistorySync.objects.filter(token=token).update(phase="done", due=None)
        check(46, 0, 0)

