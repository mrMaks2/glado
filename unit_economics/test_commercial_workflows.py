from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from openpyxl import Workbook
from rest_framework.test import APIClient

from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import sync_token_catalog
from price_tools.models import RepricerRule, RepricerUpload
from promotion_tools.models import AutoBidderRule
from statistics_app.models import Statics
from workspaces.automation import (
    AutomationBlocked,
    policy_for_token,
    record_automation_run,
)
from datetime import timedelta
from .action_plans import advance_plan, prepare_plan
from .execution_locks import locked_write, reserve, release_verified
from .financial_reports import import_report
from .models import FinancialOperation, ProductCost, ProductExecutionLock
from .lock_recovery import recover_lock


class CommercialWorkflowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="workflow", email="workflow@example.test"
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Workflow",
            wb_api_token="demo-wb-token-workflow",
            articul_numbers=["101"],
        )
        cabinet = sync_token_catalog(self.token)
        self.snapshot = ProductSnapshot.objects.create(
            cabinet_product=cabinet.cabinet_products.get(product__external_id="101"),
            captured_at=timezone.now(),
            stock=100,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def finance(self, **changes):
        return {
            "rrdId": 1,
            "rrDate": "2026-10-01",
            "saleDt": "2026-10-01",
            "nmId": 101,
            "quantity": 1,
            "docTypeName": "Продажа",
            "sellerOperName": "Продажа",
            "forPay": "800",
            "retailAmount": "1000",
            "deliveryService": "20",
            "storageFee": "0",
            "penalty": "0",
            "paidAcceptance": "0",
            "deduction": "0",
            "additionalPayment": "0",
            **changes,
        }

    def test_csv_mapping_preview_and_versioned_correction(self):
        endpoint = "/api/frontend/tools/unit-economics/financial-reports/"
        content = "Номер строки;Дата операции;Артикул WB;К перечислению Продавцу за реализованный Товар\n1;01.10.2026;101;100,25\n"
        preview = self.client.post(
            endpoint,
            {
                "token_id": self.token.id,
                "action": "preview",
                "file": SimpleUploadedFile("report.csv", content.encode("utf-8-sig")),
            },
            format="multipart",
        )
        self.assertEqual(preview.status_code, 200, preview.content)
        body = preview.json()
        self.assertEqual(body["sample"][0]["forPay"], "100.25")
        self.assertEqual(FinancialOperation.objects.count(), 0)
        confirm = {
            "token_id": self.token.id,
            "action": "confirm",
            "preview_id": body["preview_id"],
            "mapping": body["mapping"],
        }
        self.assertEqual(
            self.client.post(endpoint, confirm, format="json").status_code, 200
        )
        op = FinancialOperation.objects.get()
        altered = {**op.raw, "forPay": "120"}
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            import_report(
                self.token, self.user, [altered], corrections={"1": 1}, reason=None
            )
        with self.assertRaises(Exception):
            import_report(self.token, self.user, [altered])
        self.assertEqual(
            import_report(
                self.token,
                self.user,
                [altered],
                corrections={"1": 1},
                reason="Уточнение WB",
            )["corrected"],
            1,
        )
        op.refresh_from_db()
        self.assertEqual(op.revision, 2)
        self.assertEqual(op.revisions.get(revision=1).values["sale_payout"], "100.25")
        with self.assertRaises(Exception):
            import_report(
                self.token,
                self.user,
                [{**altered, "forPay": "130"}],
                corrections={"1": 1},
                reason="Устаревшая версия",
            )
        self.assertEqual(op.revisions.count(), 2)

    def test_xlsx_preview_preserves_identifiers_and_dates(self):
        workbook = Workbook()
        workbook.active.append(["rrdId", "rrDate", "nmId", "forPay"])
        workbook.active.append(["9223372036854775807", "2026-10-01", 101, 10.25])
        buffer = BytesIO()
        workbook.save(buffer)
        response = self.client.post(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {
                "token_id": self.token.id,
                "action": "preview",
                "file": SimpleUploadedFile("report.xlsx", buffer.getvalue()),
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sample"][0]["rrdId"], "9223372036854775807")
        workbook.active.cell(10002, 1, "2")
        oversized = BytesIO()
        workbook.save(oversized)
        rejected = self.client.post(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {
                "token_id": self.token.id,
                "action": "preview",
                "file": SimpleUploadedFile("large-sheet.xlsx", oversized.getvalue()),
            },
            format="multipart",
        )
        self.assertEqual(rejected.status_code, 400)

    def test_profit_bridge_and_bank_difference_do_not_double_charge_commission(self):
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            effective_from="2026-01-01",
            cost_price=100,
            logistics_cost=10,
            tax_rate=6,
            wb_commission_rate=20,
        )
        Statics.objects.create(
            user=self.user,
            token=self.token,
            article_number_WB="101",
            date="2026-10-01",
            total_sum_orders=1000,
            total_num_orders=1,
            buyouts_sum=1000,
            buyouts_num=1,
            adv_expenses=10,
        )
        import_report(self.token, self.user, [self.finance()])
        endpoint = "/api/frontend/tools/unit-economics/financial-reports/"
        scope = {
            "token_id": self.token.id,
            "date_from": "2026-10-01",
            "date_to": "2026-10-01",
        }
        response = self.client.post(
            endpoint,
            {
                **scope,
                "action": "reconcile",
                "report_totals": {"forPaySum": "800", "bankPaymentSum": "775"},
                "bank_payment": "770",
                "bank_date": "2026-10-03",
                "reference": "WB-1",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = self.client.get(endpoint, scope).json()["reconciliation"]
        self.assertEqual(result["profit"], 610)
        self.assertEqual(result["profit_difference"], -10)
        self.assertEqual(result["unexplained_profit"], 0)
        self.assertEqual(result["bank_vs_report"], -5)
        self.assertEqual(result["unexplained_settlement"], -5)
        self.assertEqual(
            self.client.post(
                endpoint, {**scope, "action": "reconcile", "revision": 0}, format="json"
            ).status_code,
            400,
        )

    def test_unknown_realization_adjustment_does_not_invent_profit(self):
        ProductCost.objects.create(
            user=self.user, token=self.token, article_number="101", cost_price=100
        )
        Statics.objects.create(
            user=self.user,
            token=self.token,
            article_number_WB="101",
            date="2026-10-01",
            buyouts_num=1,
            buyouts_sum=1000,
            adv_expenses=10,
        )
        import_report(
            self.token,
            self.user,
            [
                self.finance(),
                self.finance(
                    rrdId=2,
                    sellerOperName="Неизвестная корректировка реализации",
                    forPay="10",
                    retailAmount="10",
                ),
            ],
        )
        result = self.client.get(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {
                "token_id": self.token.id,
                "date_from": "2026-10-01",
                "date_to": "2026-10-01",
            },
        ).json()["reconciliation"]
        self.assertIsNone(result["profit"])
        self.assertIn("sale_operation_unclassified", result["cost_links"][1]["issues"])

    def test_return_uses_original_sale_cost_and_requires_inventory_confirmation(self):
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            effective_from="2026-01-01",
            cost_price=100,
        )
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            effective_from="2026-10-02",
            cost_price=200,
        )
        import_report(
            self.token,
            self.user,
            [
                self.finance(shkId=55),
                self.finance(
                    rrdId=2,
                    rrDate="2026-10-03",
                    saleDt="2026-10-03",
                    sellerOperName="Возврат",
                    docTypeName="Возврат",
                    shkId=55,
                    returnRestocked=True,
                ),
            ],
        )
        result = self.client.get(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {
                "token_id": self.token.id,
                "date_from": "2026-10-03",
                "date_to": "2026-10-03",
            },
        ).json()["reconciliation"]
        self.assertEqual(result["cogs"], -100)
        self.assertEqual(result["cost_links"][0]["original_operation"], "1")

    def previews(self):
        return {
            "decisions": [
                {
                    "article_id": "101",
                    "old_price": 100,
                    "new_price": 105,
                    "old_base_price": 100,
                    "new_base_price": 105,
                    "old_discount": 0,
                    "discount": 0,
                    "status": "preview",
                    "decision": "raise",
                    "metrics": {},
                }
            ],
            "status": "preview",
        }, {
            "decisions": [
                {
                    "article_id": "101",
                    "campaign_id": "1",
                    "old_bid": 100,
                    "new_bid": 105,
                    "placement": "search",
                    "actionable": True,
                    "decision": "raise",
                    "metrics": {},
                }
            ],
            "status": "preview",
            "budget": {"spent": 0},
        }

    def plan(self):
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            cost_price=10,
            tax_rate=0,
        )
        for offset in range(1, 15):
            Statics.objects.create(
                user=self.user,
                token=self.token,
                article_number_WB="101",
                date=timezone.localdate() - timedelta(days=offset),
                buyouts_num=2,
                buyouts_sum=200,
                adv_expenses=10,
            )
        RepricerRule.objects.create(user=self.user, token=self.token, is_enabled=True)
        AutoBidderRule.objects.create(
            user=self.user, token=self.token, is_enabled=True, daily_budget=100
        )
        for kind in ("repricer", "autobidder"):
            policy = policy_for_token(self.token, kind)
            policy.kill_switch = False
            policy.save()
        price, ads = self.previews()
        with (
            patch("unit_economics.action_plans.run_repricer_rule", return_value=price),
            patch("unit_economics.action_plans.run_autobidder_rule", return_value=ads),
        ):
            return prepare_plan(self.token, self.user, "101")

    def test_shared_plan_waits_for_confirmation_and_then_continues(self):
        plan = self.plan()
        with patch(
            "unit_economics.action_plans.run_repricer_rule",
            return_value={"status": "processing", "decisions": []},
        ) as writer:
            plan = advance_plan(
                plan.id, self.user, revision=plan.revision, confirmed=True
            )
            self.assertEqual(plan.status, "awaiting_confirmation")
            writer.assert_called_once()
        self.assertEqual(ProductExecutionLock.objects.get().owner, f"plan:{plan.id}")
        plan = advance_plan(
            plan.id, self.user, revision=plan.revision, reconcile_only=True
        )
        self.assertEqual(plan.status, "ready")
        with patch(
            "unit_economics.action_plans.run_autobidder_rule",
            return_value={"status": "applied", "decisions": []},
        ):
            plan = advance_plan(
                plan.id, self.user, revision=plan.revision, confirmed=True
            )
        self.assertEqual(plan.status, "completed")
        self.assertEqual(ProductExecutionLock.objects.get().owner, "")

    def test_definite_price_rejection_allows_cancelling_remaining_steps(self):
        plan = self.plan()
        upload = RepricerUpload.objects.create(
            user=self.user,
            token=self.token,
            rule=RepricerRule.objects.get(token=self.token),
        )
        with patch(
            "unit_economics.action_plans.run_repricer_rule",
            return_value={"status": "processing", "upload_id": upload.id},
        ):
            plan = advance_plan(
                plan.id, self.user, revision=plan.revision, confirmed=True
            )
        with (
            patch(
                "unit_economics.action_plans.observed_decisions",
                return_value=([False], [True]),
            ),
            patch(
                "unit_economics.action_plans.verify_reprice_upload",
                return_value={"complete": True, "rejected": [{"article_id": "101"}]},
            ),
        ):
            plan = advance_plan(
                plan.id, self.user, revision=plan.revision, reconcile_only=True
            )
        self.assertEqual(plan.status, "blocked")
        self.assertFalse(ProductExecutionLock.objects.get().owner)
        plan = advance_plan(
            plan.id, self.user, revision=plan.revision, confirmed=True, cancel=True
        )
        self.assertEqual(plan.status, "cancelled")

    def test_stale_snapshot_cannot_send_and_old_revision_cannot_execute(self):
        plan = self.plan()
        self.snapshot.stock = 1
        self.snapshot.save()
        with patch("unit_economics.action_plans.run_repricer_rule") as writer:
            with self.assertRaises(AutomationBlocked):
                advance_plan(plan.id, self.user, revision=plan.revision, confirmed=True)
            writer.assert_not_called()
        with self.assertRaises(Exception):
            advance_plan(plan.id, self.user, revision=0, confirmed=True)

    def test_unknown_send_is_not_retried_and_conflicting_writer_is_blocked(self):
        plan = self.plan()
        with patch(
            "unit_economics.action_plans.run_repricer_rule",
            side_effect=TimeoutError("timeout"),
        ) as writer:
            plan = advance_plan(
                plan.id, self.user, revision=plan.revision, confirmed=True
            )
            self.assertEqual(plan.steps[0]["status"], "unknown")
            with self.assertRaises(AutomationBlocked):
                reserve(self.token, ["101"], "another-writer")
            # Demo reconciliation confirms the simulated write without resending.
            advance_plan(plan.id, self.user, revision=plan.revision, confirmed=True)
            writer.assert_called_once()

    def test_primitive_writer_retains_lock_after_timeout(self):
        rule = RepricerRule.objects.create(user=self.user, token=self.token)

        @locked_write("repricer")
        def writer(_rule, _decisions):
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            writer(rule, [{"article_id": "101"}])
        lock = ProductExecutionLock.objects.get()
        self.assertEqual(lock.reference["state"], "unknown")
        self.assertTrue(lock.owner)

    def test_writer_recovery_releases_only_after_confirmed_target(self):
        reserve(self.token, ["101"], "autobidder:test")
        rule = AutoBidderRule.objects.create(user=self.user, token=self.token)
        ProductExecutionLock.objects.filter(token=self.token).update(
            reference={
                "kind": "autobidder",
                "rule_id": rule.id,
                "state": "unknown",
                "decisions": [
                    {"article_id": "101", "campaign_id": "1", "new_bid": "105"}
                ],
            }
        )
        with patch(
            "unit_economics.lock_recovery.fetch_campaign_states",
            return_value={"1": {"bids": {"101": 100}}},
        ):
            self.assertEqual(
                recover_lock(self.token, "101", self.user)["status"], "unresolved"
            )
        self.assertTrue(ProductExecutionLock.objects.get().owner)
        with patch(
            "unit_economics.lock_recovery.fetch_campaign_states",
            return_value={"1": {"bids": {"101": 105}}},
        ):
            self.assertEqual(
                recover_lock(self.token, "101", self.user)["status"], "applied"
            )
        self.assertFalse(ProductExecutionLock.objects.get().owner)

    def test_shared_plan_and_preview_cannot_cross_cabinet(self):
        plan = self.plan()
        other = UserWBToken.objects.create(
            user=self.user,
            token_name="Another",
            wb_api_token="demo-wb-token-another",
            articul_numbers=["101"],
        )
        response = self.client.post(
            "/api/frontend/tools/commercial-plans/",
            {
                "token_id": other.id,
                "action": "advance",
                "id": plan.id,
                "revision": plan.revision,
                "confirmed": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "draft")

    def test_combined_budget_is_rejected_when_new_price_loses_profit(self):
        plan = self.plan()
        bidder = AutoBidderRule.objects.get(token=self.token)
        bidder.daily_budget = 999
        bidder.save()
        from .action_plans import validate_joint_actions
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            validate_joint_actions(self.token, "101", plan.steps)

    def test_old_confirmation_cannot_release_a_new_operation(self):
        reserve(self.token, ["101"], "repricer:new")
        ProductExecutionLock.objects.filter(token=self.token).update(
            reference={"upload_id": 17}
        )
        release_verified(self.token, ["101"], "repricer", upload_id=16)
        self.assertEqual(ProductExecutionLock.objects.get().owner, "repricer:new")
        release_verified(self.token, ["101"], "repricer", upload_id=17)
        self.assertFalse(ProductExecutionLock.objects.get().owner)

    def test_pending_bid_run_is_attached_to_its_lock(self):
        reserve(self.token, ["101"], "autobidder:pending")
        ProductExecutionLock.objects.filter(token=self.token).update(
            reference={
                "decisions": [
                    {"article_id": "101", "campaign_id": "1", "new_bid": "105.00"}
                ]
            }
        )
        policy = policy_for_token(self.token, "autobidder")
        run = record_automation_run(
            policy,
            actor=self.user,
            entity_id="1:101:search",
            before={"bid": 100},
            after={"bid": 105, "article_id": "101", "campaign_id": "1"},
            status="pending",
        )
        self.assertEqual(
            ProductExecutionLock.objects.get().reference["run_ids"], [run.id]
        )

    def test_bid_lock_waits_for_all_campaigns(self):
        reserve(self.token, ["101"], "autobidder:new")
        ProductExecutionLock.objects.filter(token=self.token).update(
            reference={"run_ids": [1, 2]}
        )
        release_verified(self.token, ["101"], "autobidder", run_ids=[1])
        self.assertTrue(ProductExecutionLock.objects.get().owner)
        release_verified(self.token, ["101"], "autobidder", run_ids=[1, 2])
        self.assertFalse(ProductExecutionLock.objects.get().owner)
