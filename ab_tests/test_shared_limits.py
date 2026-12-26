"""Subscription-wide A/B reservations, including real PostgreSQL row locking."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from workspaces.models import Membership, Organization, Workspace
from .models import ABTest
from .services import ABTestError, ab_test_usage, create_test, open_tests_for_owner


class SharedLimitFixtures:
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user(username="ab-quota-owner")
        UserProfile.objects.get_or_create(user=self.owner, defaults={"email_verified_at": timezone.now()})
        self.subscription = Subscription.objects.create(
            user=self.owner, plan="beginner", end_date=timezone.now() + timedelta(days=30),
        )
        self.tokens = []
        self.workspaces = []
        for index in range(2):
            # Different organizations owned by the same subscriber still share it.
            org = Organization.objects.create(name=f"AB shop {index}", owner=self.owner)
            workspace = Workspace.objects.create(organization=org, name="Shop", slug="shop")
            Membership.objects.create(workspace=workspace, user=self.owner, role="owner")
            token = UserWBToken.objects.create(user=self.owner, token_name=f"Quota cabinet {index}",
                                               wb_api_token=f"demo-wb-token-shared-ab-{index}")
            MarketplaceCabinet.objects.create(workspace=workspace, token=token, name=f"Cabinet {index}")
            self.tokens.append(token)
            self.workspaces.append(workspace)
        self.validation = patch("ab_tests.services.validate_test_configuration").start()
        self.variants = patch("ab_tests.services.normalize_variants", return_value=[
            {"name": "A", "source_url": "https://example.test/a.jpg"},
            {"name": "B", "source_url": "https://example.test/b.jpg"},
        ]).start()
        self.enqueue = patch("ab_tests.views.enqueue_test").start()
        self.addCleanup(patch.stopall)

    def seed(self, token, count, *, status=ABTest.STATUS_RUNNING, actor=None, archived=False):
        start = ABTest.objects.count() + 100
        ABTest.objects.bulk_create([
            ABTest(user=actor or self.owner, token=token, nm_id=str(start + i), name=f"Fixture {start+i}",
                   status=status, archived_at=timezone.now() if archived else None)
            for i in range(count)
        ])

    def payload(self, token, article):
        return {"token_id": token.pk, "name": f"Test {article}", "nm_id": str(article), "campaign_ids": [10001]}

    def create(self, token, article, actor=None):
        actor = actor or self.owner
        actor._glado_active_workspace_id = token.cabinet.workspace_id
        return create_test(actor, self.payload(token, article))


class SharedABLimitTests(SharedLimitFixtures, TestCase):
    def test_exact_plan_boundaries_across_cabinets(self):
        for plan, limit in (("trial", 1), ("beginner", 6), ("advanced", 50)):
            with self.subTest(plan=plan):
                ABTest.objects.all().delete()
                self.subscription.plan = plan
                self.subscription.save(update_fields=["plan"])
                self.seed(self.tokens[0], limit - 1)
                self.create(self.tokens[1], 10001)
                with self.assertRaises(ABTestError) as caught:
                    self.create(self.tokens[0], 10002)
                self.assertEqual(caught.exception.details, {"scope": "subscription", "limit": limit, "used": limit})
                self.assertEqual(open_tests_for_owner(self.owner).count(), limit)

    def test_final_and_archived_tests_release_slots_but_pauses_and_schedules_keep_them(self):
        for status in (ABTest.STATUS_DRAFT, ABTest.STATUS_PAUSED, ABTest.STATUS_SCHEDULED, ABTest.STATUS_RUNNING,
                       ABTest.STATUS_COMPLETED, ABTest.STATUS_CANCELLED, ABTest.STATUS_FAILED):
            self.seed(self.tokens[0], 1, status=status)
        self.seed(self.tokens[1], 1, archived=True)
        self.assertEqual(ab_test_usage(self.owner), {"scope": "subscription", "used": 4, "limit": 6, "remaining": 2})
        self.create(self.tokens[1], 10001)
        self.create(self.tokens[1], 10002)
        with self.assertRaises(ABTestError):
            self.create(self.tokens[1], 10003)

    def test_another_subscribers_tests_do_not_consume_the_limit(self):
        other = get_user_model().objects.create_user(username="ab-other-owner")
        token = UserWBToken.objects.create(user=other, wb_api_token="demo-wb-token-other-ab")
        self.seed(token, 60, actor=other)
        self.create(self.tokens[0], 10001)
        self.assertEqual(open_tests_for_owner(self.owner).count(), 1)

    def test_team_actor_and_token_creator_share_the_cabinet_owners_subscription(self):
        member = get_user_model().objects.create_user(username="ab-team-member")
        UserProfile.objects.get_or_create(user=member, defaults={"email_verified_at": timezone.now()})
        Subscription.objects.create(user=member, plan="advanced", end_date=timezone.now()+timedelta(days=30))
        Membership.objects.create(workspace=self.workspaces[1], user=member, role="owner", invited_by=self.owner)
        token = self.tokens[1]
        token.user = member
        token.save(update_fields=["user"])
        self.seed(self.tokens[0], 5)
        self.create(token, 10001, actor=member)
        self.assertEqual(ab_test_usage(member)["used"], 6)
        self.assertEqual(ab_test_usage(member)["limit"], 6)
        with self.assertRaises(ABTestError):
            self.create(token, 10002, actor=member)

    def test_unmapped_legacy_tokens_still_share_the_owners_limit(self):
        self.seed(self.tokens[0], 6)
        MarketplaceCabinet.objects.filter(token=self.tokens[0]).delete()
        with self.assertRaises(ABTestError):
            self.create(self.tokens[1], 10001)

    def test_api_reports_shared_usage_and_rejects_creation_in_another_cabinet(self):
        self.seed(self.tokens[0], 6)
        self.owner._glado_active_workspace_id = self.workspaces[1].pk
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.get("/api/frontend/tools/ab-tests/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["usage"], {"scope": "subscription", "used": 6, "limit": 6, "remaining": 0})
        response = client.post("/api/frontend/tools/ab-tests/", self.payload(self.tokens[1], 10001), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["details"]["scope"], "subscription")
        self.validation.assert_not_called()
        self.enqueue.assert_not_called()


@skipUnlessDBFeature("has_select_for_update")
class SharedABConcurrencyTests(SharedLimitFixtures, TransactionTestCase):
    def test_two_cabinets_cannot_reserve_the_last_slot_twice(self):
        self.seed(self.tokens[0], 5)
        barrier = Barrier(2)

        def reserve(index):
            close_old_connections()
            try:
                actor = get_user_model().objects.get(pk=self.owner.pk)
                token = UserWBToken.objects.get(pk=self.tokens[index].pk)
                barrier.wait(timeout=10)
                try:
                    self.create(token, 20000 + index, actor=actor)
                    return True
                except ABTestError:
                    return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, [0, 1]))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(open_tests_for_owner(self.owner).count(), 6)
