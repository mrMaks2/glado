from unittest.mock import patch as patch_environment
"""Run against PostgreSQL. SQLite deliberately skips row-lock evidence."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature, override_settings
from django.utils import timezone

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken
from accounts.usage import ResourceLimitExceeded, reserve_parser_run
from .models import Payment
from .services import activate_subscription, apply_refund


@skipUnlessDBFeature("has_select_for_update")
class BillingConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="concurrent-billing")
        UserProfile.objects.create(user=self.user)

    def race(self, *callbacks):
        barrier = Barrier(len(callbacks))
        def run(callback):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return callback()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=len(callbacks)) as pool:
            return list(pool.map(run, callbacks))

    def payment(self):
        return Payment.objects.create(user=self.user, amount=890, subscription_plan="beginner")

    def test_two_confirmations_of_one_payment_grant_one_period(self):
        payment = self.payment()
        self.race(lambda: activate_subscription(payment), lambda: activate_subscription(payment))
        subscription = Subscription.objects.get(user=self.user)
        self.assertAlmostEqual((subscription.end_date-timezone.now()).total_seconds(), 30*86400, delta=10)

    def test_two_distinct_first_payments_grant_two_periods(self):
        first, second = self.payment(), self.payment()
        self.race(lambda: activate_subscription(first), lambda: activate_subscription(second))
        self.assertAlmostEqual((Subscription.objects.get(user=self.user).end_date-timezone.now()).total_seconds(), 60*86400, delta=10)

    def test_confirmation_racing_refund_leaves_access_revoked(self):
        payment = self.payment()
        self.race(lambda: activate_subscription(payment), lambda: apply_refund(payment, 890))
        self.assertFalse(Subscription.objects.filter(user=self.user, is_active=True).exists())

    @patch_environment.dict("os.environ", WB_SIMULATOR_URL="http://127.0.0.1:8099")
    @override_settings(EXTERNAL_MONTHLY_BUDGET_KOPECKS=300, PARSER_RUN_RESERVE_KOPECKS=300,
                       PARSER_BILLING_CAP_VERIFIED=True, WB_ISOLATED_PUBLIC_FIXTURES=True)
    def test_concurrent_reservations_cannot_overspend(self):
        Subscription.objects.create(user=self.user, plan="trial", end_date=timezone.now()+timedelta(days=14))
        token = UserWBToken.objects.create(user=self.user, wb_api_token="demo-wb-token-concurrency")
        def reserve(key):
            try:
                reserve_parser_run(token, key)
                return True
            except ResourceLimitExceeded:
                return False
        results = self.race(lambda: reserve("one"), lambda: reserve("two"))
        self.assertEqual(sorted(results), [False, True])
