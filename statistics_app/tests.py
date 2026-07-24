import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from workspaces.models import Notification

from .tasks import (
    WBSyncAuthorizationError,
    WBSyncRequestError,
    get_advert_detail_async,
    mark_cabinet_sync_completed,
    normalize_campaign_details,
    process_single_user_token,
    process_user_advertising_data_async,
    process_users_in_batches,
    resolve_sync_period,
)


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


class DailyWBDataSyncTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username="daily-wb-user",
            email="daily-wb@example.com",
            password="test-password",
        )

    def test_current_campaign_response_is_normalized_for_existing_statistics_logic(self):
        normalized = normalize_campaign_details(
            {
                "adverts": [
                    {
                        "id": 123,
                        "status": 9,
                        "nm_settings": [{"nm_id": 10001}, {"nm_id": 10002}],
                    }
                ]
            }
        )

        self.assertEqual(normalized[0]["advertId"], 123)
        self.assertEqual(normalized[0]["nm_settings"][1]["nm_id"], 10002)

    def test_current_campaign_details_use_get_with_ids_parameter(self):
        request = AsyncMock(
            return_value={"adverts": [{"id": 123, "nm_settings": [{"nm_id": 10001}]}]}
        )

        with patch("statistics_app.tasks.make_async_request", request):
            result = asyncio.run(
                get_advert_detail_async([123, 456], {"Authorization": "token"}, None)
            )

        self.assertEqual(result[0]["advertId"], 123)
        self.assertEqual(request.await_args.kwargs["method"], "GET")
        self.assertEqual(request.await_args.kwargs["params"], {"ids": "123,456"})

    def test_valid_empty_statistics_response_completes_partial_token_sync(self):
        with (
            patch(
                "statistics_app.tasks.get_orders_data_async_with_retry",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "statistics_app.tasks.get_sales_data_async_with_retry",
                new=AsyncMock(return_value=[]),
            ),
        ):
            result = asyncio.run(
                process_user_advertising_data_async(
                    SimpleNamespace(username="partial-token-user"),
                    "partial-token",
                    ["10001"],
                    1,
                    "Ограниченный",
                    token_permissions=["Статистика"],
                )
            )

        self.assertTrue(result)

    def test_daily_scheduler_queues_only_tokens_with_data_categories(self):
        eligible = UserWBToken.objects.create(
            user=self.user,
            token_name="Только аналитика",
            wb_api_token="partial-analytics-token",
            token_permissions=["Аналитика"],
        )
        UserWBToken.objects.create(
            user=self.user,
            token_name="Только контент",
            wb_api_token="content-token",
            token_permissions=["Контент"],
        )
        UserWBToken.objects.create(
            user=self.user,
            token_name="Отозванный",
            wb_api_token="revoked-token",
            token_permissions=["Статистика"],
            last_auth_error="WB отклонил авторизацию токена",
        )
        UserWBToken.objects.create(
            user=self.user,
            token_name="Демо",
            wb_api_token="demo-wb-token-scheduler",
            token_permissions=["Статистика"],
        )

        with patch.object(process_single_user_token, "apply_async") as enqueue:
            result = process_users_in_batches.run(interval=1)

        self.assertEqual(result, "Processed 1/1 batches")
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.kwargs["args"], [eligible.id, 1])

    def test_authorization_failure_is_saved_without_task_retry(self):
        token = UserWBToken.objects.create(
            user=self.user,
            token_name="Отозванный",
            wb_api_token="revoked-token",
            articul_numbers=["10001"],
            initial_sync_status="pending",
        )

        with patch(
            "statistics_app.tasks.process_user_advertising_data_async",
            new=AsyncMock(
                side_effect=WBSyncAuthorizationError("WB отклонил авторизацию токена")
            ),
        ):
            result = process_single_user_token.run(token.id, 1)

        token.refresh_from_db()
        self.assertIn("Authorization failed", result)
        self.assertIn("WB отклонил авторизацию", token.last_auth_error)
        self.assertEqual(token.initial_sync_status, "failed")

    def test_last_temporary_retry_always_sets_terminal_status(self):
        token = UserWBToken.objects.create(
            user=self.user,
            token_name="Временная ошибка",
            wb_api_token="temporary-failure-token",
            articul_numbers=["10001"],
            initial_sync_status="pending",
        )

        process_single_user_token.push_request(retries=process_single_user_token.max_retries)
        try:
            with patch(
                "statistics_app.tasks.process_user_advertising_data_async",
                new=AsyncMock(side_effect=WBSyncRequestError("WB временно недоступен")),
            ):
                result = process_single_user_token.run(token.id, 1)
        finally:
            process_single_user_token.pop_request()

        token.refresh_from_db()
        self.assertIn("Max retries exceeded", result)
        self.assertEqual(token.initial_sync_status, "failed")
        self.assertIn("WB временно недоступен", token.initial_sync_error)
