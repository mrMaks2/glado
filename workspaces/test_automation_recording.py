from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from workspaces.automation import _daily_change_percent, record_automation_run
from workspaces.models import AuditEvent, AutomationPolicy


class AutomationDecimalSnapshotTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="decimal-history")
        self.token = UserWBToken.objects.create(
            user=self.user, token_name="Decimal cabinet", wb_api_token="test-only-decimal-key",
            articul_numbers=["101"],
        )
        sync_token_catalog(self.token)

    def test_exact_nested_money_is_saved_for_repricer_and_autobidder(self):
        for kind in ("repricer", "autobidder"):
            with self.subTest(kind=kind):
                policy = AutomationPolicy.objects.create(
                    workspace=self.token.cabinet.workspace, cabinet=self.token.cabinet,
                    automation_type=kind,
                )
                before = {"price": Decimal("900.00"), "details": [{"fee": Decimal("0.10")}]}
                after = {"price": Decimal("945.00"), "details": [{"margin": Decimal("100.123456789")}]}
                run = record_automation_run(
                    policy, actor=self.user, entity_id="101", before=before,
                    after=after, status="applied",
                )
                run.refresh_from_db()
                audit = AuditEvent.objects.get(action=f"{kind}_applied")
                self.assertEqual(run.before["price"], "900.00")
                self.assertEqual(run.before["details"][0]["fee"], "0.10")
                self.assertEqual(run.after["details"][0]["margin"], "100.123456789")
                self.assertEqual(audit.before, run.before)
                self.assertEqual(audit.after, run.after)
                self.assertIsInstance(before["price"], Decimal)
                self.assertEqual(_daily_change_percent(policy, "101"), Decimal("5"))
