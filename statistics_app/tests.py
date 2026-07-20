from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from workspaces.models import Notification

from .tasks import mark_cabinet_sync_completed


User = get_user_model()


class CabinetSyncTimestampTests(TestCase):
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
