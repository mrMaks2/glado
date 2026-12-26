"""Bounds and period attribution for WB product funnel reads."""
import asyncio
from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase

from common.wb_api import WB_FUNNEL_PRODUCTS_URL
from .history_sync import daily_rows
from .tasks import WBSyncConfigurationError


class WBHistoryContractTests(SimpleTestCase):
    @patch("statistics_app.tasks.make_async_request")
    def test_largest_batch_is_one_post_with_two_separate_days(self, fetch):
        fetch.return_value = {"data": {"products": []}}
        ids = list(range(1, 1001))
        asyncio.run(daily_rows(None, {}, ids, date(2026, 12, 1)))
        fetch.assert_awaited_once()
        _, url, _, body, method = fetch.await_args.args
        self.assertEqual((url, method), (WB_FUNNEL_PRODUCTS_URL, "POST"))
        self.assertEqual(body["selectedPeriod"], {"start": "2026-12-01", "end": "2026-12-01"})
        self.assertEqual(body["pastPeriod"], {"start": "2026-11-30", "end": "2026-11-30"})
        self.assertEqual((body["nmIds"], body["limit"], body["offset"]), (ids, 1000, 0))

    @patch("statistics_app.tasks.make_async_request")
    def test_invalid_batch_cannot_send_unfiltered_or_oversized_request(self, fetch):
        for ids in ([], [1, 1], list(range(1, 1002))):
            with self.assertRaises(WBSyncConfigurationError):
                asyncio.run(daily_rows(None, {}, ids, date(2026, 12, 1)))
        fetch.assert_not_awaited()
