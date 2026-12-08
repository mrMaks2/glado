from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from price_tools.services import GOODS_PRICES_URL, verify_reprice_upload


class RepricerFreshVerificationTests(SimpleTestCase):
    def verify_with_price(self, price):
        upload = SimpleNamespace(
            id=42, external_id="42", token=SimpleNamespace(wb_api_token="test-only-key"),
            decisions=[{"article_id": "101", "new_base_price": 1056, "discount": 10}],
        )

        def wb_response(method, url, token, **kwargs):
            if url == GOODS_PRICES_URL:
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"], {"nmList": [101]})
                self.assertIs(kwargs["use_cache"], False)
                return {"data": {"listGoods": [{"nmID": 101, "discount": 10,
                        "sizes": [{"price": price, "discountedPrice": price * .9}]}]}}
            return {"data": {"status": 3, "historyGoods": [{"nmID": 101, "status": "applied"}]}}

        with patch("price_tools.services.wb_request", side_effect=wb_response) as request:
            result = verify_reprice_upload(upload)
        self.assertTrue(any(call.args[1] == GOODS_PRICES_URL for call in request.call_args_list))
        return result

    def test_completed_upload_is_confirmed_by_fresh_seller_price(self):
        result = self.verify_with_price(1056)
        self.assertTrue(result["complete"])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["verified"], ["101"])

    def test_successful_history_does_not_confirm_a_stale_seller_price(self):
        result = self.verify_with_price(1000)
        self.assertFalse(result["complete"])
        self.assertEqual(result["status"], "processing")
        self.assertEqual(result["verified"], [])
