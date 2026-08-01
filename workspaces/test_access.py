from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, UserProfile

from .access import capabilities_for_role, roles_for_capability, user_has_workspace_capability
from .models import Membership
from .services import get_or_create_personal_workspace


User = get_user_model()


class WorkspaceRoleMatrixTests(SimpleTestCase):
    def test_management_capabilities_are_limited_to_owner_and_admin(self):
        for capability in (
            "billing",
            "manage_tokens",
            "manage_team",
            "manage_alerts",
            "manage_automation",
            "statistics_sync",
        ):
            with self.subTest(capability=capability):
                self.assertEqual(roles_for_capability(capability), {"owner", "admin"})

    def test_specialists_only_receive_matching_tools(self):
        self.assertIn("unit_economics", capabilities_for_role("analyst"))
        self.assertIn("search_seo", capabilities_for_role("analyst"))
        self.assertNotIn("autobidder", capabilities_for_role("analyst"))

        self.assertIn("autobidder", capabilities_for_role("ads_manager"))
        self.assertNotIn("repricer", capabilities_for_role("ads_manager"))
        self.assertNotIn("product_cards", capabilities_for_role("ads_manager"))

        self.assertIn("repricer", capabilities_for_role("price_manager"))
        self.assertNotIn("autobidder", capabilities_for_role("price_manager"))

        self.assertIn("product_cards", capabilities_for_role("content_manager"))
        self.assertIn("auto_replies", capabilities_for_role("content_manager"))
        self.assertNotIn("repricer", capabilities_for_role("content_manager"))

        self.assertEqual(
            capabilities_for_role("viewer"),
            {"dashboard", "sales_funnel", "daily_analytics", "leftovers"},
        )


class WorkspaceRoleApiProtectionTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="rbac-owner",
            email="rbac-owner@example.test",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=self.owner, email_verified_at=timezone.now())
        self.workspace = get_or_create_personal_workspace(self.owner)
        Subscription.objects.create(
            user=self.owner,
            plan="advanced",
            is_active=True,
            end_date=timezone.now() + timedelta(days=30),
        )

        self.member = User.objects.create_user(
            username="rbac-member",
            email="rbac-member@example.test",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=self.member, email_verified_at=timezone.now())
        Subscription.objects.create(
            user=self.member,
            plan="trial",
            is_active=True,
            end_date=timezone.now() + timedelta(days=7),
        )
        self.membership = Membership.objects.create(
            workspace=self.workspace,
            user=self.member,
            role="viewer",
            invited_by=self.owner,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.member)

    def set_role(self, role):
        self.membership.role = role
        self.membership.save(update_fields=["role", "updated_at"])

    def test_account_before_personal_workspace_creation_has_owner_access(self):
        standalone = User.objects.create_user(
            username="rbac-standalone",
            password="Strong-pass-739!",
        )

        self.assertFalse(Membership.objects.filter(user=standalone).exists())
        self.assertTrue(user_has_workspace_capability(standalone, "billing"))

    def test_viewer_cannot_open_billing_or_mutate_tokens(self):
        billing = self.client.get("/api/frontend/payments/profile/")
        token_change = self.client.post("/api/frontend/tokens/", {}, format="json")
        token_list = self.client.get("/api/frontend/tokens/")

        self.assertEqual(billing.status_code, 403)
        self.assertEqual(token_change.status_code, 403)
        self.assertEqual(token_list.status_code, 200)
        self.assertFalse(token_list.json()["tokens"]["can_manage"])

    def test_admin_manages_the_organization_billing_and_tokens(self):
        self.set_role("admin")

        billing = self.client.get("/api/frontend/payments/profile/")
        token_change = self.client.post("/api/frontend/tokens/", {}, format="json")

        self.assertEqual(billing.status_code, 200)
        self.assertEqual(billing.json()["subscription"]["plan"], "advanced")
        self.assertEqual(token_change.status_code, 400)
        self.assertNotEqual(token_change.status_code, 403)

    def test_feature_endpoints_enforce_the_specialist_role(self):
        self.set_role("analyst")
        denied_autobidder = self.client.get("/api/frontend/tools/autobidder/rules/")
        allowed_unit_economics = self.client.get("/api/frontend/tools/unit-economics/costs/")

        self.set_role("ads_manager")
        allowed_autobidder = self.client.get("/api/frontend/tools/autobidder/rules/")
        denied_unit_economics = self.client.get("/api/frontend/tools/unit-economics/costs/")

        self.assertEqual(denied_autobidder.status_code, 403)
        self.assertEqual(allowed_unit_economics.status_code, 200)
        self.assertEqual(allowed_autobidder.status_code, 200)
        self.assertEqual(denied_unit_economics.status_code, 403)
