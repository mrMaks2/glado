from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.entitlements import get_entitlement_context, has_entitlement, plan_limit
from accounts.models import Subscription, UserProfile
from accounts.plans import public_plan_catalog
from glado_project.frontend_api import serialize_tokens, serialize_user
from workspaces.models import Membership, Organization, Workspace
from workspaces.services import get_or_create_personal_workspace


User = get_user_model()


class EntitlementTests(TestCase):
    def make_user(self, **changes):
        values = {"username": f"user-{User.objects.count()}", "is_active": True}
        values.update(changes)
        user = User.objects.create_user(**values)
        UserProfile.objects.create(user=user, subscription_plan="advanced")
        return user

    def subscribe(self, user, *, plan="advanced", active=True, end_delta=timedelta(days=1)):
        return Subscription.objects.create(
            user=user,
            plan=plan,
            is_active=active,
            end_date=timezone.now() + end_delta,
        )

    def test_premium_boundary_preserves_only_paid_legacy_limits(self):
        user = self.make_user()
        sub = self.subscribe(user)
        boundary = timezone.now() + timedelta(hours=2)
        sub.legacy_limits_until = boundary
        sub.save(update_fields=["legacy_limits_until"])
        for at, cap, replies in [(boundary - timedelta(seconds=1), None, None), (boundary, 2000, 2000)]:
            context = get_entitlement_context(user, at=at)
            self.assertEqual(context.limits["products"], cap)
            self.assertEqual(context.limits["auto_reply_skus"], replies)
        self.assertFalse(get_entitlement_context(user, at=sub.end_date).active)

    def test_expired_subscription_is_denied_even_if_profile_still_paid(self):
        user = self.make_user()
        self.subscribe(user, end_delta=timedelta(seconds=-1))

        context = get_entitlement_context(user)

        self.assertFalse(context.active)
        self.assertEqual(context.reason, "subscription_expired")
        self.assertFalse(has_entitlement(user, "dashboard"))

    def test_disabled_subscription_is_denied(self):
        user = self.make_user()
        self.subscribe(user, active=False)

        self.assertEqual(get_entitlement_context(user).reason, "subscription_disabled")
        self.assertFalse(has_entitlement(user))

    def test_active_plan_exposes_only_its_features_and_limits(self):
        user = self.make_user()
        self.subscribe(user, plan="trial")

        self.assertTrue(has_entitlement(user, "dashboard"))
        self.assertTrue(has_entitlement(user, "repricer"))
        self.assertTrue(has_entitlement(user, "autobidder"))
        self.assertTrue(has_entitlement(user, "ab_tests"))
        self.assertFalse(has_entitlement(user, "team_roles"))
        self.assertEqual(plan_limit(user, "products"), 100)
        self.assertEqual(plan_limit(user, "history_days"), 30)
        self.assertEqual(plan_limit(user, "repricer_skus"), 10)
        self.assertEqual(plan_limit(user, "autobidder_campaigns"), 1)
        self.assertEqual(plan_limit(user, "ab_tests"), 1)

    def test_public_plan_catalog_matches_commercial_tariff_matrix(self):
        plans = public_plan_catalog()

        self.assertEqual(
            plans["trial"]["limits"],
            {
                "wb_cabinets": 1,
                "products": 100,
                "history_days": 30,
                "auto_reply_skus": 100,
                "repricer_skus": 10,
                "autobidder_campaigns": 1,
                "ab_tests": 1,
                "team_members": 1,
                "parser_runs": 2,
            },
        )
        self.assertEqual(
            plans["beginner"]["limits"],
            {
                "wb_cabinets": 2,
                "products": 500,
                "history_days": 365,
                "auto_reply_skus": 500,
                "repricer_skus": 50,
                "autobidder_campaigns": 10,
                "ab_tests": 6,
                "team_members": 5,
                "parser_runs": 10,
            },
        )
        self.assertEqual(
            plans["advanced"]["limits"],
            {
                "wb_cabinets": 5,
                "products": 2000,
                "history_days": 730,
                "auto_reply_skus": 2000,
                "repricer_skus": 500,
                "autobidder_campaigns": 30,
                "ab_tests": 50,
                "team_members": 10,
                "parser_runs": 30,
            },
        )
        self.assertIn("team_roles", plans["beginner"]["features"])

    def test_plan_change_takes_effect_without_profile_cache_update(self):
        user = self.make_user()
        subscription = self.subscribe(user, plan="trial")
        subscription.plan = "advanced"
        subscription.save(update_fields=["plan"])

        self.assertTrue(has_entitlement(user, "team_roles"))
        self.assertEqual(get_entitlement_context(user).plan, "advanced")

    def test_disabled_user_is_denied(self):
        user = self.make_user(is_active=False)
        self.subscribe(user)

        self.assertEqual(get_entitlement_context(user).reason, "user_disabled")

    def test_staff_and_superuser_have_explicit_bypass(self):
        for attributes in ({"is_staff": True}, {"is_superuser": True}):
            with self.subTest(attributes=attributes):
                user = self.make_user(**attributes)
                context = get_entitlement_context(user)
                self.assertTrue(context.active)
                self.assertEqual(context.plan, "staff")
                self.assertTrue(context.privileged)
                self.assertTrue(context.limits["unlimited"])
                self.assertTrue(has_entitlement(user, "team_roles"))
                self.assertIsNone(plan_limit(user, "wb_cabinets"))

                serialized_user = serialize_user(user)
                serialized_tokens = serialize_tokens(user)
                self.assertTrue(serialized_user["entitlements"]["privileged"])
                self.assertEqual(serialized_user["entitlements"]["plan"], "staff")
                self.assertIsNone(serialized_tokens["max_tokens"])

    def test_team_member_inherits_active_workspace_subscription(self):
        owner = self.make_user()
        member = self.make_user()
        self.subscribe(owner, plan="advanced")
        organization = Organization.objects.create(owner=owner, name="Seller team")
        workspace = Workspace.objects.create(organization=organization, name="Main", slug="seller-team")
        Membership.objects.create(workspace=workspace, user=owner, role="owner")
        Membership.objects.create(workspace=workspace, user=member, role="analyst")

        context = get_entitlement_context(member)

        self.assertTrue(context.active)
        self.assertEqual(context.plan, "advanced")
        self.assertEqual(context.reason, "workspace_subscription")

    def test_primary_team_workspace_takes_precedence_over_members_own_trial(self):
        owner = self.make_user()
        member = self.make_user()
        self.subscribe(owner, plan="advanced")
        self.subscribe(member, plan="trial")
        personal_workspace = get_or_create_personal_workspace(member)
        organization = Organization.objects.create(owner=owner, name="Seller team")
        workspace = Workspace.objects.create(organization=organization, name="Main", slug="seller-team-trial")
        Membership.objects.create(workspace=workspace, user=owner, role="owner")
        Membership.objects.create(workspace=workspace, user=member, role="ads_manager", invited_by=owner)

        context = get_entitlement_context(member)

        self.assertEqual(context.plan, "advanced")
        self.assertEqual(context.reason, "workspace_subscription")
        self.assertTrue(has_entitlement(member, "autobidder"))
        self.assertNotEqual(personal_workspace, workspace)
        self.assertEqual(get_or_create_personal_workspace(member), workspace)
