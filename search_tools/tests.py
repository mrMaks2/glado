from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from .services import find_article_rank
from .views import _fetch_search_texts, _process_keywords_data


class SearchReportTests(SimpleTestCase):
    @patch("search_tools.views.wb_request")
    def test_basic_search_report_uses_one_hour_shared_cache(self, request_mock):
        token = SimpleNamespace(wb_api_token="basic-token")

        _fetch_search_texts(
            token,
            "1194994295",
            date(2026, 7, 1),
            date(2026, 7, 14),
            basic_token=True,
        )

        self.assertEqual(request_mock.call_args.kwargs["cache_ttl"], 3600)
        self.assertEqual(request_mock.call_args.kwargs["json"]["nmIds"], [1194994295])

    def test_search_and_campaign_metrics_are_merged_by_keyword(self):
        result = _process_keywords_data(
            {
                "data": {
                    "items": [
                        {
                            "text": "канистра",
                            "frequency": {"current": 1200},
                            "avgPosition": {"current": 7.5},
                            "openCard": {"current": 80},
                        }
                    ]
                }
            },
            {
                "keywords": [
                    {"stats": [{"keyword": "канистра", "views": 100, "clicks": 10, "sum": 250}]}
                ]
            },
        )

        row = result["queries"][0]
        self.assertEqual(row["query"], "канистра")
        self.assertEqual(row["frequency"], 1200)
        self.assertEqual(row["ctr"], 10)
        self.assertEqual(row["cpc"], 25)


class PublicPositionTrackerTests(SimpleTestCase):
    @patch("search_tools.services._search_page")
    def test_rank_uses_real_result_count_as_page_offset(self, search_mock):
        search_mock.side_effect = [
            {"data": {"products": [{"id": value} for value in range(1, 61)]}},
            {"data": {"products": [{"id": 999, "name": "Товар", "brand": "Бренд"}]}},
        ]

        result = find_article_rank("канистра", "999", max_pages=2)

        self.assertEqual(result["rank"], 61)
        self.assertEqual(result["page"], 2)
        self.assertEqual(result["position"], 1)
