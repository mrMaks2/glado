import hashlib
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from accounts.models import Subscription, UserProfile
from payments.models import Payment, PaymentNotification
from payments.views import TBankPayment
from payments.services import activate_subscription


@override_settings(TBANK_TERMINAL_KEY='test-terminal', TBANK_PASSWORD='test-password')
class WebhookContractTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='bank-contract')
        UserProfile.objects.create(user=self.user)
        self.payment = Payment.objects.create(user=self.user, amount=1290, subscription_plan='beginner',
            tbank_order_id='test-order', tbank_payment_id='bank-1')

    def send(self, status, amount=129000, **changes):
        event={'TerminalKey':'test-terminal','OrderId':'test-order','PaymentId':'bank-1',
            'Status':status,'Success':True,'Amount':amount}
        event.update(changes)
        event['Token']=TBankPayment().generate_token(event)
        return self.client.post('/payments/webhook/tbank/', event, content_type='application/json')

    def test_signature_uses_lowercase_json_boolean_and_ignores_nested_objects(self):
        # Sorted root scalar values: Amount, Password, Success, TerminalKey.
        expected = hashlib.sha256(b'100test-passwordtruetest-terminal').hexdigest()
        self.assertEqual(TBankPayment().generate_token({'TerminalKey':'test-terminal','Amount':100,
            'Success':True,'DATA':{'ignored':'value'},'Token':'ignored'}), expected)

    def test_amount_mismatch_never_grants_access(self):
        self.assertEqual(self.send('CONFIRMED', 100).status_code, 400)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())
        self.assertEqual(PaymentNotification.objects.count(), 0)

    def test_full_refund_zero_remaining_then_duplicate_confirmation_is_terminal(self):
        self.assertEqual(self.send('CONFIRMED').status_code, 200)
        self.assertEqual(self.send('REFUNDED', 0).status_code, 200)
        self.assertEqual(self.send('CONFIRMED').status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'REFUNDED')
        self.assertFalse(Subscription.objects.get(user=self.user).is_active)
        self.assertEqual(PaymentNotification.objects.count(), 2)

    def test_unverified_partial_refund_is_visible_for_reconciliation_without_guessing_total(self):
        self.send('CONFIRMED')
        end=Subscription.objects.get(user=self.user).end_date
        self.send('PARTIAL_REFUNDED', 100)
        self.send('CONFIRMED')
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'PARTIAL_REFUNDED')
        self.assertEqual(self.payment.reconciliation_reason, 'partial_refund_contract_unverified')
        self.assertEqual(Subscription.objects.get(user=self.user).end_date, end)

    @override_settings(TBANK_PARTIAL_REFUND_AMOUNT_MODE='remaining')
    def test_verified_remaining_amount_mode_uses_decimal_cumulative_refund(self):
        self.send('CONFIRMED')
        self.send('PARTIAL_REFUNDED', 128999)
        self.payment.refresh_from_db()
        self.assertEqual(str(self.payment.refunded_amount), '0.01')

    def test_authorization_and_an_outstanding_bank_order_are_not_a_grant_or_deletable(self):
        self.send('AUTHORIZED')
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())
        self.assertFalse(self.payment.can_be_deleted())

    def test_fractional_kopeck_must_never_be_truncated_to_quote(self):
        self.assertEqual(self.send("CONFIRMED",129000.5).status_code,400)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    def test_wrong_terminal_and_order_cannot_grant(self):
        self.assertEqual(self.send("CONFIRMED", TerminalKey="unrelated").status_code,400)
        self.assertEqual(self.send("CONFIRMED", OrderId="unrelated").status_code,503)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    @override_settings(TBANK_PARTIAL_REFUND_AMOUNT_MODE="remaining")
    def test_two_partial_refunds_then_old_message_then_full(self):
        self.assertEqual(self.send("CONFIRMED").status_code,200)
        initial=Subscription.objects.get(user=self.user).end_date
        for amount, refunded in [(128999, "0.01"), (128897, "1.03"), (128999,"1.03"), (128897,"1.03")]:
            self.assertEqual(self.send("PARTIAL_REFUNDED",amount).status_code,200)
            self.payment.refresh_from_db()
            self.assertEqual(str(self.payment.refunded_amount),refunded)
            self.assertEqual(Subscription.objects.get(user=self.user).end_date,initial)
        self.assertEqual(self.send("REFUNDED",0).status_code,200)
        self.assertFalse(Subscription.objects.get(user=self.user).is_active)
