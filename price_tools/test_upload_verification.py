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

    def test_one_slot_per_basic_window_eventually_reaches_seller_price(self):
        from common.wb_api import WBAPIError
        from price_tools.services import UPLOAD_GOODS_URL, UPLOAD_HISTORY_URL

        upload = SimpleNamespace(
            id=42, external_id="42", response={}, token=SimpleNamespace(wb_api_token="test-only-key"),
            decisions=[{"article_id": "101", "new_base_price": 1056, "discount": 10}],
        )
        accepted = []
        def limited(method, url, token, **kwargs):
            if len(accepted) > window:
                raise WBAPIError("Basic limit", status_code=429, payload={"retry_after": 900})
            accepted.append(url)
            if url == GOODS_PRICES_URL:
                return {"data": {"listGoods": [{"nmID": 101, "discount": 10,
                        "sizes": [{"price": 1056, "discountedPrice": 950.4}]}]}}
            return {"data": {"status": 3, "historyGoods": [{"nmID": 101, "status": "applied"}]}}
        with patch("price_tools.services.wb_request", side_effect=limited):
            for window in range(3):
                result = verify_reprice_upload(upload)
                upload.response["verification"] = result
                self.assertEqual(result["complete"], window == 2)
        self.assertEqual(accepted, [UPLOAD_HISTORY_URL,UPLOAD_GOODS_URL,GOODS_PRICES_URL])
        self.assertEqual(result["verified"], ["101"])
