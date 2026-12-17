from unittest.mock import patch as patch_environment
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from api_tokens.models import UserWBToken
from accounts.models import ExternalBudget, Subscription
from accounts.usage import ResourceLimitExceeded, reserve_parser_run, finish_parser_run, recover_expired_reservations, usage_summary


@patch_environment.dict("os.environ", WB_SIMULATOR_URL="http://127.0.0.1:8099")
@override_settings(EXTERNAL_MONTHLY_BUDGET_KOPECKS=100000, PARSER_RUN_RESERVE_KOPECKS=300,
                   PARSER_BILLING_CAP_VERIFIED=True, WB_ISOLATED_PUBLIC_FIXTURES=True)
class ParserAllowanceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="metered")
        self.subscription = Subscription.objects.create(user=self.user, plan="trial", end_date=timezone.now()+timedelta(days=14))
        self.token = UserWBToken.objects.create(user=self.user, wb_api_token="demo-wb-token-metered")

    def test_duplicates_do_not_consume_twice_and_parallel_run_is_blocked(self):
        reservation, fresh = reserve_parser_run(self.token, "request-1")
        same, duplicate = reserve_parser_run(self.token, "request-1")
        self.assertTrue(fresh)
        self.assertFalse(duplicate)
        self.assertEqual(reservation.pk, same.pk)
        with self.assertRaises(ResourceLimitExceeded):
            reserve_parser_run(self.token, "request-2")
        finish_parser_run(reservation.pk, outcome="blocked")
        second, _ = reserve_parser_run(self.token, "request-2")
        finish_parser_run(second.pk, outcome="empty")
        with self.assertRaises(ResourceLimitExceeded):
            reserve_parser_run(self.token, "request-3")
        self.assertEqual(usage_summary(self.user)["used"], 2)

    def test_crashed_worker_reservation_is_conservatively_committed(self):
        reservation, _ = reserve_parser_run(self.token, "crash")
        recover_expired_reservations(at=timezone.now()+timedelta(hours=1))
        reservation.refresh_from_db()
        self.assertEqual(reservation.state, "committed")
        self.assertEqual(reservation.outcome, "worker_outcome_unknown")
        budget = ExternalBudget.objects.get()
        self.assertEqual(budget.committed_kopecks, 300)
        self.assertEqual(budget.reserved_kopecks, 0)
        finish_parser_run(reservation.pk, outcome="late-result")
        budget.refresh_from_db()
        self.assertEqual(budget.committed_kopecks, 300)

    @override_settings(EXTERNAL_MONTHLY_BUDGET_KOPECKS=299)
    def test_global_budget_blocks_before_browser_startup(self):
        with self.assertRaises(ResourceLimitExceeded):
            reserve_parser_run(self.token, "over-budget")

    def test_release_before_execution_restores_units_and_budget(self):
        reservation, _ = reserve_parser_run(self.token, "not-started")
        finish_parser_run(reservation.pk, outcome="not_started", release=True)
        self.assertEqual(usage_summary(self.user)["remaining"], 2)
        self.assertEqual(ExternalBudget.objects.get().reserved_kopecks, 0)

    def test_early_renewal_does_not_reset_usage(self):
        reservation, _ = reserve_parser_run(self.token, "used")
        finish_parser_run(reservation.pk, outcome="success")
        self.subscription.end_date += timedelta(days=30)
        self.subscription.save()
        self.assertEqual(usage_summary(self.user)["used"], 1)

    def test_disabled_or_deleted_token_cannot_consume(self):
        self.token.is_active = False
        self.token.save()
        with self.assertRaises(ResourceLimitExceeded):
            reserve_parser_run(self.token, "disabled")

    def test_startup_error_releases_and_redelivery_cannot_charge(self):
        from common.wb_dom_parser import parser_allowance, WBDOMParserError
        from unittest.mock import patch
        with self.assertRaises(RuntimeError), parser_allowance(self.token):
            raise RuntimeError("no browser")
        self.assertEqual(usage_summary(self.user)["remaining"], 2)
        for delivery in range(2):
            from types import SimpleNamespace
            with patch("celery.current_task", SimpleNamespace(request=SimpleNamespace(id="same-job"))):
                if delivery:
                    with self.assertRaises(WBDOMParserError), parser_allowance(self.token):
                        self.fail("duplicate")
                else:
                    with parser_allowance(self.token) as measurement:
                        measurement["started"] = True
        self.assertEqual(usage_summary(self.user)["used"], 1)
