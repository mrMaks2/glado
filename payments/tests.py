from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Subscription, UserProfile

from .models import Payment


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
