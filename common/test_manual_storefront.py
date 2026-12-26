"""Inspect the last browser call without making any network requests."""
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from . import wb_dom_access, wb_dom_parser as dom
from .wb_dom_diagnostics import diagnose_wb_dom
from .wb_transport import manual_storefront_enabled, seller_page_url


@patch.dict(os.environ, WB_SIMULATOR_URL="http://wb-simulator:8099",
            GLADO_MANUAL_WB_STOREFRONT="1", DJANGO_SETTINGS_MODULE="wb_simulator.settings",
            GLADO_PRODUCTION="0")
class ManualStorefrontTests(SimpleTestCase):
    def setUp(self):
        self.target = seller_page_url("250215667")
        self.page = Mock()
        self.enterContext(patch("accounts.usage.reserve_operator_parser_run",
                                return_value=(SimpleNamespace(pk=11), True)))
        self.enterContext(patch("accounts.usage.finish_parser_run"))
        self.enterContext(patch.object(dom, "make_browser", return_value=self.page))
        self.enterContext(patch.object(dom, "close_browser"))

    def test_one_public_navigation_then_token_still_uses_simulator(self):
        self.page.run_js.return_value = {
            "url": self.target + "?temporary=secret", "httpStatus": 498, "readyState": "complete",
            "bodyText": "Доступ ограничен",
        }
        report = diagnose_wb_dom(seller_id="250215667", public_url=self.target, billing_actor=object())
        self.page.get.assert_called_once_with(self.target, retry=0, timeout=6.0)
        self.assertFalse(report["success"])
        self.assertEqual(report["error"], "wb_block_page")
        self.assertEqual(report["requested"]["url"], self.target)
        self.assertEqual(report["attempts"][0]["http_status"], 498)
        self.assertEqual(report["attempts"][0]["url"], self.target)
        self.assertIsNone(wb_dom_access._active_checks.get())
        self.page.run_js.return_value = {"bodyText": "У продавца пока нет товаров"}
        diagnose_wb_dom(seller_id="9001", billing_actor=object())
        self.assertEqual(self.page.get.call_args.args[0], "http://wb-simulator:8099/wb/www.wildberries.ru/seller/9001")

    def test_navigation_http_status_is_read_when_the_parser_only_reports_a_timeout(self):
        self.page.run_js.side_effect = [{"url": self.target, "readyState": "complete"}, 498]
        with patch.object(dom, "wait_for_seller_dom", return_value=({}, "pending")):
            report = diagnose_wb_dom(seller_id="250215667", public_url=self.target, billing_actor=object())
        self.page.get.assert_called_once()
        self.assertEqual(report["error"], "wb_block_page")
        self.assertEqual(report["attempts"][0]["http_status"], 498)
        self.assertFalse(report["dom_opened"])

    def test_redirect_cannot_supply_another_sellers_cards(self):
        self.page.run_js.return_value = {"url": seller_page_url("123"), "cards": [{"article": "987"}]}
        report = diagnose_wb_dom(seller_id="250215667", public_url=self.target, billing_actor=object(), max_scrolls=0)
        self.assertEqual(report["error"], "wb_unexpected_seller_url")
        self.assertEqual(report["rows"], [])
        self.page.get.assert_called_once()

    def test_reservation_is_bound_to_seller_and_single_use(self):
        from .wb_transport import wb_transport_url

        with wb_dom_access.parser_allowance(None, actor=object(), seller_id="250215667") as check:
            check["public_url"] = self.target
            with self.assertRaises(dom.WBDOMParserError):
                wb_transport_url(seller_page_url("9001"))
            self.assertFalse(check["started"])
            self.assertEqual(wb_transport_url(self.target), self.target)
            with self.assertRaises(dom.WBDOMParserError):
                wb_transport_url(self.target)
        self.assertIsNone(wb_dom_access._active_checks.get())

    def test_batch_keeps_separate_reservations_and_skips_missing_token(self):
        self.page.run_js.return_value = {"bodyText": "У продавца пока нет товаров"}
        reservations = [(SimpleNamespace(pk=11), True), (SimpleNamespace(pk=12), True)]
        with patch("accounts.usage.reserve_parser_run", side_effect=reservations), \
                patch("accounts.usage.finish_parser_run") as finish, patch.object(dom.NavigationRateLimiter, "wait"):
            report = wb_dom_access.parse_wb_dom_prices_batch(
                ["9001", "888", "9002"], billing_tokens={"9001": object(), "9002": object()})
        self.assertEqual([x["status"] for x in report["results"]], ["empty", "error", "empty"])
        self.assertEqual(report["sessions"], 1)
        self.assertEqual([call.args[0].split("/")[-1] for call in self.page.get.call_args_list], ["9001", "9002"])
        self.assertEqual({call.args[0] for call in finish.call_args_list}, {11, 12})
        self.assertTrue(all(not call.kwargs["release"] for call in finish.call_args_list))
        self.assertIsNone(wb_dom_access._active_checks.get())

    def test_public_route_is_explicit_and_local_only(self):
        self.assertTrue(manual_storefront_enabled())
        for name, value in (("GLADO_MANUAL_WB_STOREFRONT", "0"), ("GLADO_PRODUCTION", "1"),
                            ("DJANGO_SETTINGS_MODULE", "glado_project.settings"), ("WB_SIMULATOR_URL", "")):
            with self.subTest(name=name), patch.dict(os.environ, {name: value}):
                self.assertFalse(manual_storefront_enabled())
                with self.assertRaises(dom.WBDOMParserError):
                    diagnose_wb_dom(seller_id="250215667", public_url=self.target, billing_actor=object())
        self.page.get.assert_not_called()
