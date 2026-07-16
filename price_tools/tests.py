from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from .services import fetch_price_rows, fetch_wb_prices_api_rows


class RepricerPriceSourceTests(SimpleTestCase):
    def setUp(self):
        self.token = SimpleNamespace(id=7, wb_api_token="token")

    @patch("price_tools.services.wb_request")
    def test_prices_api_is_paginated_and_filtered(self, request_mock):
        first_page = [{"nmID": index, "discount": 10, "sizes": [{"price": 100}]} for index in range(1, 1001)]
        request_mock.side_effect = [
            {"data": {"listGoods": first_page}},
            {"data": {"listGoods": [{"nmID": 1001, "discount": 5, "sizes": [{"price": 200}]}]}},
        ]

        rows = fetch_wb_prices_api_rows(self.token, ["1001"])

        self.assertEqual([row["article"] for row in rows], ["1001"])
        self.assertEqual(request_mock.call_count, 2)
        self.assertEqual(request_mock.call_args_list[1].kwargs["params"]["offset"], 1000)

    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.fetch_dom_price_rows")
    @patch("price_tools.services.fetch_wb_prices_api_rows")
    @patch("price_tools.services.known_articles", return_value=["101", "102"])
    def test_prices_api_is_used_only_for_articles_missing_from_dom(
        self,
        _known_articles,
        api_mock,
        dom_mock,
        _product_names,
    ):
        dom_mock.return_value = [
            {
                "article": "101",
                "product_name": "",
                "price": 100,
                "discount": 0,
                "discounted_price": 100,
                "status": "WB DOM seller",
            }
        ]
        api_mock.return_value = [
            {
                "article": "102",
                "product_name": "",
                "price": 200,
                "discount": 0,
                "discounted_price": 200,
                "status": "WB Prices API",
            }
        ]

        rows, source, error = fetch_price_rows(SimpleNamespace(), self.token)

        self.assertEqual([row["article"] for row in rows], ["101", "102"])
        self.assertEqual(source, "wb_dom+prices_api_fallback")
        self.assertEqual(error, "")
        dom_mock.assert_called_once()
        self.assertEqual(dom_mock.call_args.args[2], {"article_ids": ["101", "102"]})
        self.assertEqual(api_mock.call_args.args[1], ["102"])
