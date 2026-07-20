from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from workspaces.models import Notification

from .tasks import mark_cabinet_sync_completed, resolve_sync_period


User = get_user_model()


class CabinetSyncTimestampTests(TestCase):
    def test_queued_backfill_keeps_start_and_expands_through_latest_complete_day(self):
        date_from, date_to = resolve_sync_period(
            3,
            date_from="2026-07-17",
            date_to="2026-07-19",
            today=date(2026, 7, 22),
        )

        self.assertEqual(date_from, "2026-07-17")
        self.assertEqual(date_to, "2026-07-21")

    def test_successful_daily_statistics_sync_refreshes_cabinet_timestamp(self):
        user = User.objects.create_user(username="daily-sync-owner", password="test-password")
        token = UserWBToken.objects.create(
            user=user,
            token_name="Daily sync cabinet",
            wb_api_token="demo-daily-sync-token",
            articul_numbers=["10001"],
            articles_synced_at=timezone.now() - timedelta(days=3),
        )
        cabinet = sync_token_catalog(token, ["10001"])
        old_timestamp = cabinet.last_synced_at
        alert = Notification.objects.create(
            workspace=cabinet.workspace,
            user=user,
            kind=f"cabinet_stale_{cabinet.id}",
            title=f"Данные кабинета «{cabinet.name}» устарели",
            message="Успешной синхронизации не было 48 часов или более.",
            severity="warning",
        )

        updated = mark_cabinet_sync_completed(token)

        cabinet.refresh_from_db()
        self.assertEqual(updated, 1)
        self.assertGreater(cabinet.last_synced_at, old_timestamp)
        self.assertLess(timezone.now() - cabinet.last_synced_at, timedelta(seconds=5))
        self.assertEqual(cabinet.status, "ready")
        alert.refresh_from_db()
        self.assertEqual(alert.status, "resolved")
        self.assertIsNotNone(alert.resolved_at)
