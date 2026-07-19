from unittest.mock import patch

from django.contrib.auth.models import User
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse

from accounts.models import Subscription, UserProfile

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
        self.assertLess(quote["amount"], 500)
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

    def test_full_refund_revokes_only_matching_current_entitlement(self):
        payment = self.payment()
        activate_subscription(payment)

        apply_refund(payment, 990)

        payment.refresh_from_db()
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(payment.status, "REFUNDED")
        self.assertFalse(subscription.is_active)
        self.assertEqual(SubscriptionChange.objects.filter(change_type="refunded").count(), 1)
