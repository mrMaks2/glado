from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.legal import contract_bundle, legal_launch_ready, public_manifest
from accounts.models import Subscription, UserProfile
from common.error_reporting import scrub_error_event
from payments.models import Payment
from workspaces.services import get_or_create_personal_workspace


def accepted_terms():
    manifest = public_manifest()
    return {"user_agreement": True, "business_use": True,
            "legal_version": manifest["version"], "legal_digest": manifest["digest"]}


class LegalBundleTests(TestCase):
    def test_digest_changes_when_terms_or_recipient_changes(self):
        original = public_manifest()["digest"]
        from pathlib import Path
        read = Path.read_text

        def changed(path, *args, **kwargs):
            value = read(path, *args, **kwargs)
            return value + "\n<p>Changed obligations</p>" if path.name == "user-agreement.html" else value

        with patch.object(Path, "read_text", changed):
            self.assertNotEqual(original, public_manifest()["digest"])

    @override_settings(LEGAL_OPERATOR_VERIFIED=True, PD_OPERATOR_NOTICE_VERIFIED=True,
                       DATA_LOCALIZATION_VERIFIED=True, DATA_RETENTION_VERIFIED=True)
    def test_flags_cannot_open_real_users_without_published_processors(self):
        self.assertFalse(legal_launch_ready())

    def test_error_reporting_has_no_request_message_breadcrumbs_or_local_values(self):
        event = {"event_id": "safe-id", "message": "private support text", "request": {"email": "private"},
                 "breadcrumbs": [{"message": "token"}], "user": {"email": "private"},
                 "exception": {"values": [{"type": "ValueError", "value": "customer email",
                     "stacktrace": {"frames": [{"function": "process", "lineno": 5,
                         "filename": "private-path", "vars": {"token": "secret"}}]}}]}}
        cleaned = scrub_error_event(event, {})
        self.assertEqual(cleaned, {"event_id": "safe-id", "exception": {"values": [
            {"type": "ValueError", "stacktrace": {"frames": [{"function": "process", "lineno": 5}]}}]}})

    @override_settings(DEBUG=True, REGISTRATION_ENABLED=False)
    def test_owner_can_close_registration_independently(self):
        client = APIClient()
        self.assertIs(client.get("/api/frontend/bootstrap/").json()["registration_available"], False)
        self.assertEqual(client.post("/api/frontend/auth/register/", {}, format="json").status_code,503)

    @override_settings(DEBUG=False, WB_SIMULATOR_URL="", WB_ISOLATED_PUBLIC_FIXTURES=False, PUBLIC_DATA_ACCESS_VERIFIED=False, EXTERNAL_MONTHLY_BUDGET_KOPECKS=999999)
    def test_budget_does_not_replace_permission_for_the_public_data_source(self):
        from accounts.usage import ResourceLimitExceeded, reserve_operator_parser_run, reserve_parser_run
        from types import SimpleNamespace
        # Refusal must happen before any database reservation or network work.
        with self.assertRaises(ResourceLimitExceeded):
            reserve_parser_run(SimpleNamespace(), "no-network")
        with self.assertRaises(ResourceLimitExceeded):
            reserve_operator_parser_run(SimpleNamespace(), "no-network")


@override_settings(DEBUG=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   WB_SIMULATOR_URL="", SECURE_SSL_REDIRECT=False)
class LegalAcceptanceTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.payload = {"email": "legal-signup@example.test", "password": "Long-Legal-Password-839!",
                        "password2": "Long-Legal-Password-839!", **accepted_terms()}

    @override_settings(DEBUG=False)
    @patch.dict("os.environ", {"WB_SIMULATOR_URL": ""})
    def test_real_signup_is_closed_before_infrastructure_is_defined(self):
        response = self.client.post("/api/frontend/auth/register/", self.payload, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(get_user_model().objects.filter(email=self.payload["email"]).exists())

    @override_settings(DEBUG=False)
    @patch.dict("os.environ", {"WB_SIMULATOR_URL": "http://127.0.0.1:8099", "WB_SIMULATOR_ALLOWED_HOSTS": "127.0.0.1"})
    def test_isolated_simulator_remains_available_with_production_style_debug_setting(self):
        response = self.client.get("/api/frontend/legal/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["registration_available"])

    def test_obsolete_or_missing_terms_and_business_attestation_do_not_create_accounts(self):
        for changes in ({"legal_digest": "old"}, {"legal_version": "old"}, {"business_use": False},
                        {"user_agreement": False}):
            with self.subTest(changes=changes):
                response = self.client.post("/api/frontend/auth/register/", {**self.payload, **changes}, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertFalse(get_user_model().objects.filter(email=self.payload["email"]).exists())

    @patch("glado_project.frontend_api.send_email_verification")
    def test_registration_records_exact_documents_and_actor_without_trusting_client_snapshot(self, _mail):
        response = self.client.post("/api/frontend/auth/register/", {**self.payload, "agreement_snapshot": {"fake": True}}, format="json")
        self.assertEqual(response.status_code, 201, response.json())
        profile = UserProfile.objects.get(user__email=self.payload["email"])
        snapshot = profile.agreement_snapshot
        self.assertEqual(snapshot["digest"], public_manifest()["digest"])
        self.assertEqual(snapshot["documents"], contract_bundle()["documents"])
        self.assertEqual(snapshot["acceptance"]["actor_id"], profile.user_id)
        self.assertTrue(snapshot["acceptance"]["business_use"])
        self.assertNotIn("fake", snapshot)

    def test_public_manifest_reports_current_hash_and_availability_without_caching(self):
        response = self.client.get("/api/frontend/legal/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["legal"]["digest"], public_manifest()["digest"])
        self.assertNotIn("html", response.json()["legal"]["documents"]["agreement"])
        self.assertEqual(response["Cache-Control"], "no-store")


@override_settings(PAYMENTS_ENABLED=True, TBANK_TERMINAL_KEY="terminal-test", TBANK_PASSWORD="test-only",
                   TBANK_RECEIPT_TAXATION="usn_income", TBANK_RECEIPT_TAX="none", SECURE_SSL_REDIRECT=False)
class CheckoutLegalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="legal-payer", email="payer@example.test")
        UserProfile.objects.get_or_create(user=self.user)
        get_or_create_personal_workspace(self.user)
        Subscription.objects.update_or_create(user=self.user, defaults={"plan": "beginner", "is_active": True,
            "end_date": timezone.now() + timedelta(days=30)})
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    @patch("glado_project.frontend_api.TBankPayment.init_payment")
    def test_bank_configuration_alone_cannot_open_checkout(self, bank):
        response = self.client.post("/api/frontend/payments/create/", {"plan_type": "beginner", **accepted_terms()}, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Payment.objects.filter(user=self.user).exists())
        bank.assert_not_called()

    @patch("glado_project.frontend_api.legal_launch_ready", return_value=True)
    @patch("glado_project.frontend_api.TBankPayment.init_payment")
    def test_stale_checkout_is_rejected_before_order_or_bank_call(self, bank, _ready):
        response = self.client.post("/api/frontend/payments/create/", {"plan_type": "beginner", **accepted_terms(), "legal_digest": "stale"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(Payment.objects.filter(user=self.user).exists())
        bank.assert_not_called()

    @patch("glado_project.frontend_api.legal_launch_ready", return_value=True)
    @patch("glado_project.frontend_api.TBankPayment.init_payment", return_value={"Success": True, "PaymentId": "legal-1", "Status": "NEW", "PaymentURL": "https://bank.example.test/payment"})
    def test_order_freezes_the_accepted_text_price_period_and_shared_limits(self, _bank, _ready):
        profile = self.client.get("/api/frontend/payments/profile/").json()
        terms = profile["quotes"]["beginner"]["terms"]
        for stale in (None, "obsolete"):
            refused = self.client.post("/api/frontend/payments/create/", {"plan_type": "beginner", "terms":stale, **accepted_terms()}, format="json")
            self.assertEqual(refused.status_code, 409)
            _bank.assert_not_called()
        response = self.client.post("/api/frontend/payments/create/", {"plan_type": "beginner", "terms":terms, **accepted_terms()}, format="json")
        self.assertEqual(response.status_code, 200, response.json())
        payment = Payment.objects.get(user=self.user)
        snapshot = payment.contract_snapshot
        self.assertEqual(snapshot["documents"], contract_bundle()["documents"])
        self.assertEqual(snapshot["plan"]["limits"]["ab_tests"], 6)
        self.assertEqual(snapshot["plan"]["quoted_amount"], "1290.00")
        self.assertEqual(snapshot["acceptance"]["actor_id"], self.user.pk)


class SupportRetentionTests(TestCase):
    def test_only_old_resolved_unheld_support_is_removed_and_payments_survive(self):
        from accounts.tasks import cleanup_closed_support
        from support_chat.models import SupportConversation, SupportMessage
        user = get_user_model().objects.create_user(username="retention-client")
        payment = Payment.objects.create(user=user, amount="1290.00", subscription_plan="beginner")
        old = timezone.now() - timedelta(days=4 * 366)
        conversations = []
        for status, hold in (("resolved", False), ("waiting_user", False), ("resolved", True)):
            conversation = SupportConversation.objects.create(requester=user, subject="Private subject", status=status,
                legal_hold=hold, last_message_at=old)
            SupportMessage.objects.create(conversation=conversation, author_role="customer", body="Private body")
            SupportConversation.objects.filter(pk=conversation.pk).update(updated_at=old)
            conversations.append(conversation.pk)
        cleanup_closed_support()
        self.assertFalse(SupportConversation.objects.filter(pk=conversations[0]).exists())
        self.assertEqual(SupportConversation.objects.filter(pk__in=conversations[1:]).count(), 2)
        self.assertEqual(SupportMessage.objects.count(), 2)
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        from django.db.models.deletion import ProtectedError
        with self.assertRaises(ProtectedError):
            user.delete()
