"""Public WB history bounds, independently checked against the dated contract."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from .tasks import get_sales_funnel_alternative_async


class WBHistoryContractTests(SimpleTestCase):
    @patch('statistics_app.tasks.timezone.localdate', return_value=date(2026, 12, 16))
    def test_long_report_only_requests_available_week_and_twenty_items(self, _today):
        with patch('statistics_app.tasks.fetch_history_async', new_callable=AsyncMock) as fetch:
            fetch.return_value = []
            asyncio.run(get_sales_funnel_alternative_async(
                list(range(101, 122)), '2026-11-16', '2026-12-15', {}, None,
            ))
        self.assertEqual(fetch.await_count, 2)
        first, second = fetch.await_args_list
        self.assertEqual(first.args[2], list(range(101, 121)))
        self.assertEqual(second.args[2], [121])
        self.assertEqual(first.args[3:5], ('2026-12-10', '2026-12-15'))
        self.assertEqual(second.args[3:5], ('2026-12-10', '2026-12-15'))

    @patch('statistics_app.tasks.timezone.localdate', return_value=date(2026, 12, 16))
    def test_past_report_does_not_send_an_impossible_request(self, _today):
        with patch('statistics_app.tasks.fetch_history_async', new_callable=AsyncMock) as fetch:
            result = asyncio.run(get_sales_funnel_alternative_async(
                [101], '2026-11-01', '2026-11-30', {}, None,
            ))
        self.assertEqual(result, [])
        fetch.assert_not_awaited()

    @patch('statistics_app.tasks.timezone.localdate', return_value=date(2026, 12, 16))
    def test_future_end_is_not_sent_to_wb(self, _today):
        with patch('statistics_app.tasks.fetch_history_async', new_callable=AsyncMock) as fetch:
            fetch.return_value = []
            asyncio.run(get_sales_funnel_alternative_async(
                [101], '2026-12-15', '2026-12-31', {}, None,
            ))
        self.assertEqual(fetch.await_args.args[3:5], ('2026-12-15', '2026-12-16'))
