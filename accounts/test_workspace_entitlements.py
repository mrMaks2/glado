from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from accounts.entitlements import get_entitlement_context, plan_limit
from accounts.models import Subscription
from workspaces.models import Organization, Workspace, Membership
from catalog.models import MarketplaceCabinet
from api_tokens.models import UserWBToken
from common.wb_api import get_accessible_wb_tokens


class WorkspaceEntitlementIsolationTests(TestCase):
    def test_paid_membership_never_subsidizes_another_organization(self):
        User = get_user_model()
        member = User.objects.create_user(username="multi-team")
        paid = User.objects.create_user(username="paid-owner")
        unpaid = User.objects.create_user(username="unpaid-owner")
        Subscription.objects.create(user=paid, plan="advanced", end_date=timezone.now()+timedelta(days=30))
        workspaces = []
        token_ids = []
        for owner in (paid, unpaid):
            org = Organization.objects.create(name=owner.username, owner=owner)
            workspace = Workspace.objects.create(organization=org, name="Shop", slug="shop")
            Membership.objects.create(workspace=workspace, user=member, role="analyst")
            token = UserWBToken.objects.create(user=owner, wb_api_token='demo-wb-token-'+owner.username)
            MarketplaceCabinet.objects.create(workspace=workspace, token=token, name='Shop')
            token_ids.append(token.pk)
            workspaces.append(workspace)
        member._glado_active_workspace_id = workspaces[0].pk
        self.assertTrue(get_entitlement_context(member).active)
        self.assertEqual(list(get_accessible_wb_tokens(member).values_list('pk', flat=True)), [token_ids[0]])
        member._glado_active_workspace_id = workspaces[1].pk
        self.assertFalse(get_entitlement_context(member).active)
        self.assertEqual(list(get_accessible_wb_tokens(member).values_list('pk', flat=True)), [token_ids[1]])
        # A personal paid subscription also cannot unlock the unpaid organization.
        Subscription.objects.create(user=member, plan="advanced", end_date=timezone.now()+timedelta(days=30))
        self.assertFalse(get_entitlement_context(member).active)

    def test_owner_limits_cannot_be_inherited_from_another_owners_invitation(self):
        User = get_user_model()
        owner = User.objects.create_user(username='own-basic')
        sponsor = User.objects.create_user(username='other-premium')
        Subscription.objects.create(user=owner, plan='beginner', end_date=timezone.now()+timedelta(days=30))
        Subscription.objects.create(user=sponsor, plan='advanced', end_date=timezone.now()+timedelta(days=30))
        org=Organization.objects.create(name='Other team', owner=sponsor)
        workspace=Workspace.objects.create(organization=org, name='Other', slug='other')
        Membership.objects.create(workspace=workspace, user=owner, role='analyst', invited_by=sponsor)
        self.assertEqual(plan_limit(owner, 'team_members'), 10)
        self.assertEqual(plan_limit(owner, 'team_members', own_subscription=True), 5)
