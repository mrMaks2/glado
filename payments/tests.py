from unittest.mock import patch

from django.contrib.auth.models import User
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse

from accounts.models import Subscription, UserProfile
from accounts.plans import PLAN_DEFINITIONS

from .models import Payment, SubscriptionChange
from .services import activate_subscription, apply_refund, payment_quote, schedule_downgrade


@override_settings(FRONTEND_URL="https://stage.glado.systems")
class PaymentReturnTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="payment-user",
            email="payment@example.com",
            password="test-password",
        )
        UserProfile.objects.create(user=self.user)
        self.payment = Payment.objects.create(
            user=self.user,
            amount=990,
            subscription_plan="beginner",
            status="NEW",
            tbank_payment_id="123456",
            tbank_order_id="order-1",
        )

    @patch("payments.views.TBankPayment.get_payment_status")
    def test_successful_return_activates_subscription_and_redirects_to_frontend(
        self,
        get_payment_status,
    ):
        get_payment_status.return_value = {
            "Success": True,
            "Status": "CONFIRMED",
            "Amount": 99000,
        }

        response = self.client.get(
            reverse(
                "payments:payment_return",
                kwargs={"payment_id": self.payment.id},
            )
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            (
                "https://stage.glado.systems/payments"
                f"?payment_status=success&payment_id={self.payment.id}"
            ),
        )
        self.payment.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.payment.status, "succeeded")
        self.assertEqual(self.user.profile.subscription_plan, "beginner")
        self.assertTrue(
            Subscription.objects.filter(
                user=self.user,
                plan="beginner",
                is_active=True,
            ).exists()
        )


class SubscriptionLifecycleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="billing-user", password="password")
        UserProfile.objects.create(user=self.user)

    def payment(self, *, plan="beginner", action="purchase", amount=990):
        return Payment.objects.create(
            user=self.user,
            amount=amount,
            subscription_plan=plan,
            action=action,
            tbank_order_id=f"order-{Payment.objects.count()}",
        )

    def test_renewal_preserves_remaining_paid_days(self):
        original_end = timezone.now() + timedelta(days=12)
        Subscription.objects.create(
            user=self.user,
            plan="beginner",
            end_date=original_end,
            is_active=True,
        )
        payment = self.payment(action="renew")

        activate_subscription(payment)

        subscription = Subscription.objects.get(user=self.user)
        self.assertAlmostEqual(
            (subscription.end_date - original_end).total_seconds(),
            timedelta(days=30).total_seconds(),
            delta=2,
        )

    def test_repeated_confirmation_is_idempotent(self):
        payment = self.payment()
        activate_subscription(payment)
        first_end = Subscription.objects.get(user=self.user).end_date

        activate_subscription(payment)

        self.assertEqual(Subscription.objects.get(user=self.user).end_date, first_end)
        self.assertEqual(SubscriptionChange.objects.filter(payment=payment).count(), 1)

    def test_partial_refund_then_repeated_confirmation_never_extends_access(self):
        payment = self.payment()
        activate_subscription(payment)
        end = Subscription.objects.get(user=self.user).end_date
        apply_refund(payment, 1)
        activate_subscription(payment)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "PARTIAL_REFUNDED")
        self.assertEqual(Subscription.objects.get(user=self.user).end_date, end)

    def test_full_refund_then_repeated_confirmation_never_reactivates(self):
        payment = self.payment()
        activate_subscription(payment)
        apply_refund(payment, 990)
        activate_subscription(payment)
        self.assertFalse(Subscription.objects.get(user=self.user).is_active)
        self.assertEqual(SubscriptionChange.objects.filter(payment=payment, change_type="started").count(), 1)

    def test_refund_before_confirmation_blocks_late_grant(self):
        payment = self.payment()
        apply_refund(payment, 990)
        activate_subscription(payment)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    def test_refund_of_earlier_renewal_removes_only_its_days(self):
        first, second = self.payment(), self.payment(action="renew")
        activate_subscription(first)
        activate_subscription(second)
        end = Subscription.objects.get(user=self.user).end_date
        apply_refund(first, 990)
        apply_refund(first, 990)
        subscription = Subscription.objects.get(user=self.user)
        self.assertTrue(subscription.is_active)
        self.assertEqual(subscription.end_date, end - timedelta(days=30))

    def test_refunded_upgrade_restores_previous_plan_and_preserves_days(self):
        activate_subscription(self.payment())
        end = Subscription.objects.get(user=self.user).end_date
        upgrade = self.payment(plan="advanced", action="upgrade", amount=500)
        activate_subscription(upgrade)
        apply_refund(upgrade, 500)
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "beginner")
        self.assertEqual(subscription.end_date, end)

    def test_expired_prorated_quote_cannot_purchase_a_full_period(self):
        Subscription.objects.create(user=self.user, plan="beginner", end_date=timezone.now()-timedelta(days=1))
        upgrade = self.payment(plan="advanced", action="upgrade", amount=1)
        activate_subscription(upgrade)
        upgrade.refresh_from_db()
        self.assertEqual(upgrade.reconciliation_reason, "stale_upgrade_quote")
        self.assertIsNone(upgrade.entitlement_applied_at)
        self.assertEqual(Subscription.objects.get(user=self.user).plan, "beginner")

    def test_refund_of_upgrade_preserves_a_later_fully_paid_premium_renewal(self):
        activate_subscription(self.payment())
        upgrade = self.payment(plan="advanced", action="upgrade", amount=500)
        activate_subscription(upgrade)
        activate_subscription(self.payment(plan="advanced", action="renew", amount=2490))
        end = Subscription.objects.get(user=self.user).end_date
        apply_refund(upgrade, 500)
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "advanced")
        self.assertEqual(subscription.end_date, end)

    def test_equal_grant_times_and_reverse_quote_order_preserve_paid_renewal(self):
        instant = timezone.now()
        with patch("payments.services.timezone.now", return_value=instant):
            activate_subscription(self.payment())
            renewal = self.payment(plan="advanced", action="renew", amount=2490)
            upgrade = self.payment(plan="advanced", action="upgrade", amount=500)
            activate_subscription(upgrade)
            activate_subscription(renewal)
            end = Subscription.objects.get(user=self.user).end_date
            apply_refund(upgrade, 500)
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "advanced")
        self.assertEqual(subscription.end_date, end)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.subscription_plan, "advanced")

    def test_equal_grant_times_do_not_preserve_a_fully_refunded_renewal(self):
        instant = timezone.now()
        with patch("payments.services.timezone.now", return_value=instant):
            activate_subscription(self.payment())
            upgrade = self.payment(plan="advanced", action="upgrade", amount=500)
            activate_subscription(upgrade)
            renewal = self.payment(plan="advanced", action="renew", amount=2490)
            activate_subscription(renewal)
            apply_refund(renewal, 2490)
            apply_refund(upgrade, 500)
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "beginner")
        self.assertEqual(subscription.end_date, instant + timedelta(days=30))

    def test_authorized_return_does_not_grant_unsettled_payment(self):
        payment = self.payment()
        with patch("payments.views.TBankPayment.get_payment_status", return_value={"Success": True, "Status": "AUTHORIZED"}):
            self.client.get(reverse("payments:payment_return", kwargs={"payment_id": payment.id}))
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    def test_purchase_after_expiry_starts_a_full_new_quota_cycle(self):
        from accounts.usage import allowance_period
        old = timezone.now()-timedelta(days=40)
        subscription = Subscription.objects.create(user=self.user, plan='beginner', end_date=timezone.now()-timedelta(days=10))
        Subscription.objects.filter(pk=subscription.pk).update(start_date=old)
        activate_subscription(self.payment())
        subscription.refresh_from_db()
        start, end = allowance_period(subscription, timezone.now())
        self.assertAlmostEqual((end-start).total_seconds(), 30*86400, delta=2)

    def test_upgrade_uses_prorated_difference_and_keeps_period_end(self):
        end_date = timezone.now() + timedelta(days=15)
        Subscription.objects.create(
            user=self.user,
            plan="beginner",
            end_date=end_date,
            is_active=True,
        )
        quote = payment_quote(self.user, "advanced")
        self.assertEqual(quote["action"], "upgrade")
        self.assertGreater(quote["amount"], 0)
        self.assertLess(quote["amount"], PLAN_DEFINITIONS["advanced"]["amount"] - PLAN_DEFINITIONS["beginner"]["amount"])
        payment = self.payment(plan="advanced", action="upgrade", amount=quote["amount"])

        activate_subscription(payment)

        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "advanced")
        self.assertEqual(subscription.end_date, end_date)

    def test_downgrade_is_scheduled_for_period_end(self):
        end_date = timezone.now() + timedelta(days=20)
        Subscription.objects.create(
            user=self.user,
            plan="advanced",
            end_date=end_date,
            is_active=True,
        )

        subscription = schedule_downgrade(self.user, "beginner")

        self.assertEqual(subscription.next_plan, "beginner")
        change = SubscriptionChange.objects.get(change_type="downgrade_scheduled")
        self.assertEqual(change.effective_at, end_date)

    def test_upgrade_quote_uses_the_previously_paid_legacy_tier_price(self):
        at=timezone.now()
        Subscription.objects.create(user=self.user, plan='beginner', end_date=at+timedelta(days=15), legacy_limits_until=at+timedelta(days=15))
        quote=payment_quote(self.user, 'advanced', at=at)
        # Half a period at the difference between 2490 target and 990 paid tier.
        self.assertEqual(quote['amount'], 750)

    def test_full_refund_revokes_only_matching_current_entitlement(self):
        payment = self.payment()
        activate_subscription(payment)

        apply_refund(payment, 990)

        payment.refresh_from_db()
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(payment.status, "REFUNDED")
        self.assertFalse(subscription.is_active)
        self.assertEqual(SubscriptionChange.objects.filter(change_type="refunded").count(), 1)
