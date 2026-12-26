from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from common import wb_dom_access, wb_dom_parser
from common.wb_dom_diagnostics import diagnose_wb_dom, page_dom_diagnostics
from common.wb_dom_parser import WBDOMParserError
from workspaces.models import AutomationPolicy, AutomationRun
from workspaces.services import get_or_create_personal_workspace

from .models import RepricerArticleRule, RepricerLog
from .services import (
    cache_repricer_rows,
    decide_reprice,
    fetch_dom_price_rows,
    fetch_dom_price_rows_with_retry,
    fetch_price_rows,
    fetch_wb_prices_api_rows,
    get_or_create_repricer_rule,
    hourly_reprice_active_tokens,
    known_articles,
    resolve_cabinet_dom_seller_id,
    retry_transient_dom_batch,
    run_repricer_rule,
    serialize_repricer_rule,
    sync_repricer_article_rules,
    update_repricer_rule,
)
from .tasks import execute_repricer_rollback, retry_deferred_wb_dom, run_hourly_repricer, run_wb_dom_diagnostic


class RepricerPriceSourceTests(SimpleTestCase):
    def setUp(self):
        self.token = SimpleNamespace(id=7, wb_api_token="token")

    @patch("price_tools.services.wb_request")
    def test_prices_api_uses_bulk_article_filter_instead_of_full_catalog(self, request_mock):
        request_mock.return_value = {
            "data": {
                "listGoods": [
                    {"nmID": 1001, "discount": 5, "sizes": [{"price": 200}]},
                ]
            }
        }

        rows = fetch_wb_prices_api_rows(self.token, ["1001"])

        self.assertEqual([row["article"] for row in rows], ["1001"])
        request_mock.assert_called_once_with(
            "POST",
            "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter",
            self.token.wb_api_token,
            params=None,
            json={"nmList": [1001]},
        )

    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.fetch_dom_price_rows")
    @patch("price_tools.services.fetch_wb_prices_api_rows")
    @patch("price_tools.services.known_articles", return_value=["101", "102"])
    def test_prices_api_verifies_dom_prices_and_fills_missing_articles(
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
                "article": "101",
                "product_name": "",
                "price": 100,
                "discount": 0,
                "discounted_price": 100,
                "seller_price_verified": True,
                "status": "WB Prices API",
            },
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
        self.assertEqual(source, "wb_dom+prices_api_verification")
        self.assertEqual(error, "")
        dom_mock.assert_called_once()
        dom_mock.assert_called_once_with(ANY, self.token)
        self.assertEqual(api_mock.call_args.args[1], ["101", "102"])
        self.assertTrue(rows[0]["seller_price_verified"])

    @patch("accounts.usage.public_data_authorized",new=lambda: True)
    @patch("price_tools.services.parse_wb_dom_prices")
    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.resolve_cabinet_dom_seller_id", return_value="92041")
    def test_dom_parser_receives_only_the_cabinet_seller(self, _seller_mock, _names_mock, parser_mock):
        parser_mock.return_value = {"101": {"article": "101", "price": 100}}

        rows = fetch_dom_price_rows(SimpleNamespace(), self.token)

        self.assertEqual(rows[0]["article"], "101")
        parser_mock.assert_called_once_with(seller_id="92041", billing_token=self.token)

    @patch("price_tools.services.fetch_dom_price_rows")
    def test_repricer_retries_transient_dom_state_before_api_fallback(self, dom_mock):
        dom_mock.side_effect = [
            WBDOMParserError("wb_dom_not_ready"),
            [{"article": "101", "price": 100}],
        ]

        rows = fetch_dom_price_rows_with_retry(SimpleNamespace(), self.token, max_attempts=2)

        self.assertEqual(rows[0]["article"], "101")
        self.assertEqual(dom_mock.call_count, 2)

    @patch("price_tools.services.fetch_dom_price_rows")
    def test_repricer_does_not_immediately_retry_block_page(self, dom_mock):
        dom_mock.side_effect = WBDOMParserError("wb_block_page")

        with self.assertRaisesMessage(WBDOMParserError, "wb_block_page"):
            fetch_dom_price_rows_with_retry(SimpleNamespace(), self.token)

        dom_mock.assert_called_once()

    @patch("price_tools.services.parse_wb_dom_prices_batch")
    def test_batch_retries_not_ready_seller_after_main_flow(self, batch_mock):
        batch_mock.return_value = {
            "processed": 1,
            "sessions": 1,
            "deferred_seller_ids": [],
            "results": [
                {
                    "seller_id": "77",
                    "status": "success",
                    "rows": {"101": {"article": "101", "price": 100}},
                    "rows_count": 1,
                }
            ],
        }
        initial = {
            "processed": 2,
            "sessions": 1,
            "deferred_seller_ids": ["77", "88"],
            "results": [
                {
                    "seller_id": "77",
                    "status": "deferred",
                    "state": "wb_dom_not_ready",
                    "rows": {},
                },
                {
                    "seller_id": "88",
                    "status": "deferred",
                    "state": "wb_block_page",
                    "rows": {},
                },
            ],
        }

        result = retry_transient_dom_batch(initial)

        batch_mock.assert_called_once_with(["77"])
        by_seller = {item["seller_id"]: item for item in result["results"]}
        self.assertEqual(by_seller["77"]["status"], "success")
        self.assertEqual(by_seller["77"]["attempts"], 2)
        self.assertEqual(by_seller["77"]["first_attempt_state"], "wb_dom_not_ready")
        self.assertEqual(by_seller["88"]["status"], "deferred")
        self.assertEqual(result["deferred_seller_ids"], ["88"])

    @patch("requests.get")
    def test_unknown_seller_never_inferred_from_public_card(self, request_mock):
        token = SimpleNamespace(id=7, seller_id="cabinet-uuid", wb_api_token="token")
        self.assertEqual(resolve_cabinet_dom_seller_id(token), "")
        request_mock.assert_not_called()

    @patch("requests.get")
    def test_numeric_cabinet_seller_does_not_require_catalog_lookup(self, request_mock):
        token = SimpleNamespace(id=7, seller_id="92041", wb_api_token="token")

        self.assertEqual(resolve_cabinet_dom_seller_id(token), "92041")
        request_mock.assert_not_called()

    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.fetch_dom_price_rows")
    @patch("price_tools.services.fetch_wb_prices_api_rows")
    @patch("price_tools.services.known_articles", return_value=["101"])
    def test_prices_api_fallback_is_used_after_dom_retries_are_exhausted(
        self,
        _known_articles,
        api_mock,
        dom_mock,
        _product_names,
    ):
        dom_mock.side_effect = WBDOMParserError("wb_page_stuck_loading")
        api_mock.return_value = [
            {
                "article": "101",
                "product_name": "",
                "price": 100,
                "discount": 0,
                "discounted_price": 100,
                "status": "WB Prices API",
            }
        ]

        rows, source, error = fetch_price_rows(SimpleNamespace(), self.token)

        self.assertEqual([row["article"] for row in rows], ["101"])
        self.assertEqual(source, "wb_prices_api_fallback")
        self.assertEqual(error, "wb_page_stuck_loading")

    def test_only_articles_saved_on_token_are_known_to_repricer(self):
        owner = SimpleNamespace()
        token = SimpleNamespace(user=owner, articul_numbers=[101, "102", 101])
        with patch("catalog.services.plan_limit", return_value=2000):
            articles = known_articles(owner, token, {"article_ids": ["999"]})

        self.assertEqual(articles, ["101", "102"])

    def test_reprice_does_not_apply_marketing_rounding(self):
        article_rule = SimpleNamespace(
            strategy="raise_to_max",
            min_price=Decimal("0"),
            max_price=Decimal("200"),
            target_margin=Decimal("20"),
            price_step=Decimal("23.45"),
            max_change_percent=Decimal("80"),
            keep_discount=False,
            include_ad_cost=False,
            minimum_profit=Decimal("0"),
        )

        result = decide_reprice(
            {
                "article": "101",
                "price": "100.00",
                "discounted_price": "100.00",
                "discount": 0,
                "seller_base_price": "100.00",
                "seller_discounted_price": "100.00",
                "seller_price_verified": True,
            },
            article_rule,
            {},
        )

        self.assertEqual(result["new_price"], Decimal("124.00"))
        self.assertEqual(result["new_base_price"], Decimal("124.00"))

    @patch(
        "price_tools.services.fetch_wb_prices_api_rows",
        return_value=[
            {
                "article": "101",
                "price": 100,
                "discounted_price": 100,
                "seller_price_verified": True,
            }
        ],
    )
    @patch("price_tools.services.cache_repricer_rows")
    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.known_articles", return_value=["101"])
    @patch("price_tools.services.resolve_cabinet_dom_seller_id", return_value="77")
    @patch("price_tools.services.is_demo_token", return_value=False)
    @patch("price_tools.services.parse_wb_dom_prices_batch")
    @patch("api_tokens.models.UserWBToken.objects.get_active_tokens")
    def test_hourly_refresh_only_uses_prices_api(
        self,
        active_tokens_mock,
        batch_mock,
        _demo_mock,
        _seller_mock,
        _articles_mock,
        _names_mock,
        cache_mock,
        _api_mock,
    ):
        token = SimpleNamespace(id=7, user=SimpleNamespace(), articul_numbers=[101], wb_api_token="token",
                                repricer_rules=MagicMock())
        rule = SimpleNamespace(market_interval=0, article_rules=MagicMock())
        rule.article_rules.all.return_value = [SimpleNamespace(article_id="101", is_enabled=True, strategy="corridor")]
        token.repricer_rules.filter.return_value.prefetch_related.return_value = [rule]
        queryset = active_tokens_mock.return_value
        queryset.filter.return_value.select_related.return_value.distinct.return_value.order_by.return_value = [token]
        batch_mock.return_value = {
            "results": [
                {
                    "seller_id": "77",
                    "status": "success",
                    "rows": {"101": {"article": "101", "price": 100, "discounted_price": 100}},
                }
            ]
        }

        report = hourly_reprice_active_tokens()

        batch_mock.assert_not_called()
        _api_mock.assert_called_once()
        self.assertEqual(report["processed"], 1)
        self.assertEqual(report["deferred_token_ids"], [])
        cache_mock.assert_called_once()

    @patch("price_tools.tasks.retry_deferred_wb_dom.apply_async")
    @patch("price_tools.tasks.process_enabled_repricer_rules", return_value=[])
    @patch(
        "price_tools.tasks.hourly_reprice_active_tokens",
        return_value={
            "processed": 1,
            "deferred_token_ids": [7],
            "results": [{"token_id": 7, "error": "DOM and API failed"}],
        },
    )
    @patch("price_tools.tasks.release_hourly_repricer_lock")
    @patch("price_tools.tasks.acquire_hourly_repricer_lock", return_value="lock")
    def test_hourly_refresh_schedules_deferred_retry_after_main_flow(
        self,
        _acquire_mock,
        _release_mock,
        _refresh_mock,
        rules_mock,
        retry_mock,
    ):
        run_hourly_repricer.run()

        rules_mock.assert_called_once_with(token_ids=[])
        retry_mock.assert_called_once_with(args=[[7], [7]])

    @patch("price_tools.tasks.retry_deferred_wb_dom.apply_async")
    @patch("price_tools.tasks.process_enabled_repricer_rules", return_value=[])
    @patch(
        "price_tools.tasks.hourly_reprice_active_tokens",
        return_value={
            "processed": 1,
            "deferred_token_ids": [7],
            "results": [{"token_id": 7, "rows": 1, "source": "wb_prices_api_fallback"}],
        },
    )
    @patch("price_tools.tasks.release_hourly_repricer_lock")
    @patch("price_tools.tasks.acquire_hourly_repricer_lock", return_value="lock")
    def test_hourly_refresh_uses_fresh_fallback_without_duplicate_retry_application(
        self,
        _acquire_mock,
        _release_mock,
        _refresh_mock,
        rules_mock,
        retry_mock,
    ):
        run_hourly_repricer.run()

        rules_mock.assert_called_once_with(token_ids=[7])
        retry_mock.assert_called_once_with(args=[[7], []])

    @patch("price_tools.tasks.process_enabled_repricer_rules", return_value=[{"rule_id": 3, "status": "sent"}])
    @patch(
        "price_tools.tasks.hourly_reprice_active_tokens",
        return_value={
            "processed": 1,
            "deferred_token_ids": [],
            "results": [{"token_id": 7, "rows": 2, "source": "wb_dom"}],
        },
    )
    def test_deferred_retry_applies_rules_only_after_successful_refresh(self, refresh_mock, rules_mock):
        result = retry_deferred_wb_dom.run([7], [7])

        refresh_mock.assert_called_once_with(token_ids=[7])
        rules_mock.assert_called_once_with(token_ids=[7])
        self.assertEqual(result["repricer_rules"][0]["status"], "sent")

    @patch("price_tools.tasks.process_enabled_repricer_rules")
    @patch(
        "price_tools.tasks.hourly_reprice_active_tokens",
        return_value={
            "processed": 1,
            "deferred_token_ids": [],
            "results": [{"token_id": 7, "rows": 2, "source": "wb_dom"}],
        },
    )
    def test_deferred_retry_does_not_apply_a_rule_already_processed_by_fallback(self, _refresh_mock, rules_mock):
        result = retry_deferred_wb_dom.run([7], [])

        rules_mock.assert_not_called()
        self.assertEqual(result["repricer_rules"], [])


class WBDOMParserCompatibilityTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("accounts.usage.reserve_parser_run", return_value=(SimpleNamespace(pk=11), True)))
        self.enterContext(patch("accounts.usage.finish_parser_run"))
        self.enterContext(wb_dom_access.parser_allowance(object(), seller_id="77"))

    @patch("common.wb_dom_parser.browser_major_version", return_value=150)
    @patch("common.wb_dom_parser.UserAgent")
    def test_user_agent_rotation_matches_installed_chromium(self, user_agent_class_mock, _version_mock):
        user_agent_class_mock.return_value = SimpleNamespace(
            random=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            )
        )

        user_agent = wb_dom_parser.get_user_agent()

        self.assertIn("Chrome/150.0.0.0", user_agent)
        user_agent_class_mock.assert_called_once_with(
            browsers=["Chrome", "Edge"],
            os=["Windows"],
            platforms=["desktop"],
        )

    @patch(
        "common.wb_dom_parser.get_user_agent",
        return_value=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
        ),
    )
    def test_browser_sessions_never_repeat_the_same_user_agent(self, _user_agent_mock):
        previous = wb_dom_parser._LAST_SESSION_USER_AGENT
        wb_dom_parser._LAST_SESSION_USER_AGENT = ""
        try:
            first = wb_dom_parser.get_session_user_agent(150)
            second = wb_dom_parser.get_session_user_agent(150)
        finally:
            wb_dom_parser._LAST_SESSION_USER_AGENT = previous

        self.assertNotEqual(first, second)
        self.assertIn("Chrome/150.0.0.0", first)
        self.assertIn("Chrome/150.0.0.0", second)

    @patch("common.wb_dom_parser.parse_seller_page")
    @patch("common.wb_dom_parser.make_browser")
    @patch("common.wb_dom_parser.close_browser")
    def test_restored_parser_is_compatible_with_cabinet_price_service(
        self,
        close_browser_mock,
        make_browser_mock,
        seller_mock,
    ):
        page = make_browser_mock.return_value
        seller_mock.return_value = {"101": {"article": "101", "price": 100}}

        rows = wb_dom_parser.parse_wb_dom_prices(seller_id="77")

        self.assertEqual(rows["101"]["price"], 100)
        seller_mock.assert_called_once_with(page, "77", article_ids=None, max_scrolls=12)
        close_browser_mock.assert_called_once_with(page)

    @patch("common.wb_dom_parser.parse_seller_page", side_effect=RuntimeError("browser failed"))
    @patch("common.wb_dom_parser.make_browser")
    @patch("common.wb_dom_parser.close_browser")
    def test_restored_parser_wraps_errors_and_still_closes_browser(
        self,
        close_browser_mock,
        make_browser_mock,
        _seller_mock,
    ):
        page = make_browser_mock.return_value

        with self.assertRaisesMessage(WBDOMParserError, "browser failed"):
            wb_dom_parser.parse_wb_dom_prices(seller_id="77")

        close_browser_mock.assert_called_once_with(page)

    @patch("common.wb_dom_parser._reap_browser_processes")
    @patch("common.wb_dom_parser._expand_process_tree", return_value={101: 123.0})
    def test_browser_cleanup_deletes_temporary_profile_and_reaps_tracked_processes(self, _expand_mock, reap_mock):
        page = MagicMock()
        page._glado_browser_processes = {101: 123.0}
        page._glado_delete_browser_data = True

        wb_dom_parser.close_browser(page)

        page.quit.assert_called_once_with(timeout=2.0, force=True, del_data=True)
        reap_mock.assert_called_once_with({101: 123.0})

    @patch("common.wb_dom_parser._reap_browser_processes")
    @patch("common.wb_dom_parser._expand_process_tree", return_value={})
    def test_browser_cleanup_preserves_explicit_profile(self, _expand_mock, _reap_mock):
        page = MagicMock()
        page._glado_delete_browser_data = False

        wb_dom_parser.close_browser(page)

        page.quit.assert_called_once_with(timeout=2.0, force=True, del_data=False)

    @patch.dict("os.environ", {"WB_SIMULATOR_URL": ""})
    def test_seller_page_extracts_cards_with_single_dom_snapshot_per_poll(self):
        page = MagicMock()
        first = {
            "bodyText": "Каталог продавца",
            "height": 1000,
            "cards": [
                {
                    "article": "101",
                    "productName": "Первый",
                    "priceText": "100 ₽",
                    "fullText": "100 ₽",
                }
            ],
        }
        second = {
            "bodyText": "Каталог продавца",
            "height": 2000,
            "cards": first["cards"]
            + [
                {
                    "article": "102",
                    "productName": "Второй",
                    "priceText": "200 ₽",
                    "fullText": "200 ₽",
                }
            ],
        }
        page.run_js.side_effect = [first, second, second]

        with patch("common.wb_dom_parser.time.sleep"):
            rows = wb_dom_parser.parse_seller_page(page, "77", max_scrolls=3)

        self.assertEqual(set(rows), {"101", "102"})
        page.get.assert_called_once_with(
            "https://www.wildberries.ru/seller/77",
            retry=0,
            timeout=6.0,
        )
        self.assertEqual(page.run_js.call_count, 3)
        page.eles.assert_not_called()

    def test_wb_verification_reload_gets_bounded_dom_wait_grace(self):
        class ContextLostError(Exception):
            pass

        page = MagicMock()
        clock = {"value": 0.0}
        calls = {"value": 0}
        pending = {"bodyText": "", "cards": []}
        cards = {
            "bodyText": "catalog",
            "cards": [{"article": "101", "priceText": "100"}],
        }

        def run_js(*_args, **_kwargs):
            calls["value"] += 1
            if calls["value"] == 2:
                raise ContextLostError("document was replaced")
            return cards if clock["value"] >= 1.1 else pending

        def sleep(seconds):
            clock["value"] += seconds

        page.run_js.side_effect = run_js
        with (
            patch("common.wb_dom_parser.time.monotonic", side_effect=lambda: clock["value"]),
            patch("common.wb_dom_parser.time.sleep", side_effect=sleep),
        ):
            snapshot, state = wb_dom_parser.wait_for_seller_dom(page, deadline=1.0)

        self.assertEqual(state, "cards_found")
        self.assertEqual(snapshot["cards"][0]["article"], "101")
        self.assertLessEqual(clock["value"], 1.2)

    def test_blocked_page_is_deferred_without_immediate_retry(self):
        page = MagicMock()
        page.run_js.return_value = {
            "bodyText": "Что-то не так... Подозрительная активность. captcha-support@wb.ru",
            "cards": [],
        }

        with self.assertRaisesMessage(wb_dom_parser.WBDOMPageStateError, "wb_block_page"):
            wb_dom_parser.parse_seller_page(page, "77", max_scrolls=0)

        page.get.assert_called_once()
        self.assertEqual(page.run_js.call_count, 1)

    @patch("common.wb_dom_parser.NavigationRateLimiter.wait")
    @patch("common.wb_dom_parser.parse_seller_page")
    @patch("common.wb_dom_parser.close_browser")
    @patch("common.wb_dom_parser.make_browser")
    def test_batch_reuses_browser_for_fifteen_cabinets(
        self,
        make_browser_mock,
        close_browser_mock,
        parse_seller_mock,
        _rate_wait_mock,
    ):
        pages = [MagicMock(), MagicMock()]
        pages[0]._glado_user_agent = "ua-1"
        pages[1]._glado_user_agent = "ua-2"
        make_browser_mock.side_effect = pages
        parse_seller_mock.return_value = {"101": {"article": "101"}}

        report = wb_dom_parser.parse_wb_dom_prices_batch(
            [str(index) for index in range(16)],
            session_size=15,
        )

        self.assertEqual(report["processed"], 16)
        self.assertEqual(report["sessions"], 2)
        self.assertEqual(make_browser_mock.call_count, 2)
        self.assertEqual([item["user_agent"] for item in report["results"][:15]], ["ua-1"] * 15)
        self.assertEqual(report["results"][15]["user_agent"], "ua-2")
        self.assertEqual(close_browser_mock.call_count, 2)

    @patch("common.wb_dom_parser.NavigationRateLimiter.wait")
    @patch(
        "common.wb_dom_parser.parse_seller_page",
        side_effect=wb_dom_parser.WBDOMPageStateError("wb_block_page"),
    )
    @patch("common.wb_dom_parser.close_browser")
    @patch("common.wb_dom_parser.make_browser")
    def test_batch_puts_blocked_page_into_deferred_queue(
        self,
        make_browser_mock,
        close_browser_mock,
        parse_seller_mock,
        _rate_wait_mock,
    ):
        report = wb_dom_parser.parse_wb_dom_prices_batch(["77"], session_size=10)

        self.assertEqual(report["deferred_seller_ids"], ["77"])
        self.assertEqual(report["results"][0]["status"], "deferred")
        parse_seller_mock.assert_called_once()
        make_browser_mock.assert_called_once()
        close_browser_mock.assert_called_once()

    def test_navigation_rate_is_evenly_limited_to_ten_per_minute(self):
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        limiter = wb_dom_parser.NavigationRateLimiter(10)
        with patch("common.wb_dom_parser.time.monotonic", side_effect=lambda: clock[0]), patch(
            "common.wb_dom_parser.time.sleep", side_effect=advance
        ) as sleep_mock:
            limiter.wait()
            limiter.wait()
            limiter.wait()

        self.assertEqual([call.args[0] for call in sleep_mock.call_args_list], [6.0, 6.0])

    @patch("common.wb_dom_parser._reap_browser_processes")
    @patch(
        "common.wb_dom_parser._child_process_snapshot",
        side_effect=[{100: 1.0}, {100: 1.0, 101: 2.0}],
    )
    @patch("common.wb_dom_parser.get_session_user_agent", return_value="test-ua")
    @patch("common.wb_dom_parser.get_chromium_options")
    @patch("common.wb_dom_parser.ChromiumPage", side_effect=RuntimeError("start failed"))
    def test_browser_process_is_reaped_when_chromium_start_fails(
        self,
        _chromium_mock,
        _options_mock,
        _user_agent_mock,
        _snapshot_mock,
        reap_mock,
    ):
        with self.assertRaisesMessage(RuntimeError, "start failed"):
            wb_dom_parser.make_browser()

        reap_mock.assert_called_once_with({101: 2.0})


class WBDOMDiagnosticTests(SimpleTestCase):
    def setUp(self):
        from contextlib import nullcontext
        self.enterContext(patch.object(wb_dom_access, "parser_allowance", side_effect=lambda *a, **k: nullcontext({})))

    def test_product_cards_take_priority_over_loading_placeholder(self):
        page = MagicMock()
        page.url = "https://www.wildberries.ru/seller/77"
        page.title = "Wildberries"
        page.run_js.return_value = {
            "readyState": "complete",
            "userAgent": "diagnostic-ua",
            "htmlLength": 12000,
            "bodyText": "Загружаем товары",
            "cards": [{"article": "101"}],
        }

        snapshot = page_dom_diagnostics(page)

        self.assertEqual(snapshot["page_state"], "product_cards_found")
        self.assertTrue(snapshot["dom_opened"])

    @patch(
        "common.wb_dom_diagnostics.page_dom_diagnostics",
        return_value={
            "dom_accessible": True,
            "dom_opened": True,
            "page_state": "product_cards_found",
            "user_agent": "diagnostic-ua",
        },
    )
    @patch("common.wb_dom_diagnostics.wb_dom_parser.parse_seller_page")
    @patch("common.wb_dom_diagnostics.wb_dom_parser.make_browser")
    @patch("common.wb_dom_diagnostics.wb_dom_parser.close_browser")
    def test_diagnostics_adapts_to_restored_parser_without_changing_it(
        self,
        close_browser_mock,
        make_browser_mock,
        seller_mock,
        _snapshot_mock,
    ):
        page = make_browser_mock.return_value
        seller_mock.return_value = {"101": {"article": "101", "price": 100}}

        report = diagnose_wb_dom(seller_id="77")

        self.assertTrue(report["success"])
        self.assertTrue(report["dom_opened"])
        self.assertEqual(report["rows_count"], 1)
        self.assertEqual(report["rows"][0]["article"], "101")
        self.assertEqual(report["attempts"][0]["page_state"], "product_cards_found")
        seller_mock.assert_called_once_with(page, "77", max_scrolls=2)
        close_browser_mock.assert_called_once_with(page)

    @patch(
        "common.wb_dom_diagnostics.page_dom_diagnostics",
        side_effect=[
            {
                "dom_accessible": True,
                "dom_opened": True,
                "page_state": "dom_open_no_cards",
                "user_agent": "diagnostic-ua-1",
            },
            {
                "dom_accessible": True,
                "dom_opened": True,
                "page_state": "product_cards_found",
                "user_agent": "diagnostic-ua-2",
            },
        ],
    )
    @patch("common.wb_dom_diagnostics.wb_dom_parser.parse_seller_page")
    @patch("common.wb_dom_diagnostics.wb_dom_parser.make_browser")
    @patch("common.wb_dom_diagnostics.wb_dom_parser.close_browser")
    def test_diagnostics_retries_not_ready_state_in_same_user_request(
        self,
        close_browser_mock,
        make_browser_mock,
        seller_mock,
        _snapshot_mock,
    ):
        first_page = MagicMock()
        second_page = MagicMock()
        make_browser_mock.side_effect = [first_page, second_page]
        seller_mock.side_effect = [
            WBDOMParserError("wb_dom_not_ready"),
            {"101": {"article": "101", "price": 100}},
        ]

        report = diagnose_wb_dom(seller_id="77")

        self.assertTrue(report["success"])
        self.assertEqual(report["rows_count"], 1)
        self.assertEqual(len(report["attempts"]), 2)
        self.assertEqual(report["attempts"][0]["status"], "retrying")
        self.assertEqual(report["attempts"][1]["status"], "success")
        self.assertEqual(seller_mock.call_count, 2)
        self.assertEqual(close_browser_mock.call_args_list[0].args[0], first_page)
        self.assertEqual(close_browser_mock.call_args_list[1].args[0], second_page)


class WBDOMDiagnosticTaskTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_user(username="parser-admin", is_superuser=True, is_staff=True)
        self.user = User.objects.create_user(username="parser-user")
        self.token = UserWBToken.objects.create(
            user=self.superuser,
            token_name="Diagnostic cabinet",
            wb_api_token="diagnostic-token",
            seller_id="77",
            articul_numbers=[101, 102],
        )

    @patch("price_tools.tasks.resolve_cabinet_dom_seller_id", return_value="77")
    @patch("price_tools.tasks.diagnose_wb_dom", return_value={"success": True, "attempts": []})
    def test_task_rechecks_superuser_access(self, diagnose_mock, _seller_mock):
        result = run_wb_dom_diagnostic.run(self.superuser.id, token_id=self.token.id, request_id="req-1")

        self.assertTrue(result["success"])
        self.assertEqual(result["request_id"], "req-1")
        self.assertEqual(result["cabinet"]["token_id"], self.token.id)
        diagnose_mock.assert_called_once_with(seller_id="77", billing_actor=self.superuser)

        with self.assertRaises(PermissionError):
            run_wb_dom_diagnostic.run(self.user.id, token_id=self.token.id)

    @patch("price_tools.tasks.resolve_cabinet_dom_seller_id", return_value="77")
    @patch(
        "price_tools.tasks._diagnostic_prices_fallback",
        return_value=([{"article": "101", "price": 100, "source": "WB Prices API"}], ""),
    )
    @patch(
        "price_tools.tasks.diagnose_wb_dom",
        return_value={"success": False, "error": "wb_block_page", "attempts": [], "rows": [], "rows_count": 0},
    )
    def test_uses_cabinet_prices_api_when_wb_blocks_dom(self, _diagnose_mock, fallback_mock, _seller_mock):
        result = run_wb_dom_diagnostic.run(self.superuser.id, token_id=self.token.id, request_id="req-2")

        self.assertTrue(result["success"])
        self.assertEqual(result["parser_status"], "fallback")
        self.assertEqual(result["dom_error"], "wb_block_page")
        self.assertEqual(result["rows_count"], 1)
        fallback_mock.assert_called_once()
        self.assertEqual(fallback_mock.call_args.args[0].id, self.token.id)

    @patch("price_tools.tasks._diagnostic_prices_fallback")
    @patch("price_tools.tasks.diagnose_wb_dom", return_value={"success": True, "attempts": []})
    def test_manual_seller_id_runs_without_token_fallback(self, diagnose_mock, fallback_mock):
        result = run_wb_dom_diagnostic.run(self.superuser.id, seller_id="92041", request_id="req-3")

        self.assertTrue(result["success"])
        self.assertIsNone(result["cabinet"]["token_id"])
        self.assertEqual(result["cabinet"]["seller_id"], "92041")
        diagnose_mock.assert_called_once_with(seller_id="92041", billing_actor=self.superuser)
        fallback_mock.assert_not_called()

        with self.assertRaises(ValueError):
            run_wb_dom_diagnostic.run(self.superuser.id, seller_id="not-a-number")


    @patch("price_tools.tasks.manual_storefront_enabled", return_value=True)
    @patch("price_tools.tasks.diagnose_wb_dom")
    def test_public_diagnostic_requires_manual_queue_and_matching_seller(self, diagnose, _enabled):
        url = "https://www.wildberries.ru/seller/250215667"
        with self.assertRaises(ValueError):
            run_wb_dom_diagnostic.run(self.superuser.id, seller_id="250215667", public_url=url)
        with patch.object(run_wb_dom_diagnostic.request, "delivery_info", {"routing_key": "wb-manual"}):
            with self.assertRaises(ValueError):
                run_wb_dom_diagnostic.run(self.superuser.id, token_id=self.token.id, public_url=url)
            with self.assertRaises(ValueError):
                run_wb_dom_diagnostic.run(self.superuser.id, seller_id="123", public_url=url)
            diagnose.assert_not_called()
            diagnose.return_value = {"success": False}
            result = run_wb_dom_diagnostic.run(self.superuser.id, seller_id="250215667", public_url=url)
            self.assertFalse(result["fallback_recommended"])
            diagnose.assert_called_once_with(seller_id="250215667", billing_actor=self.superuser, public_url=url)


class WBDOMDiagnosticAPITests(TestCase):
    run_url = "/api/frontend/tools/public-data-check/run/"

    def setUp(self):
        self.client = APIClient()
        self.superuser = User.objects.create_user(username="diagnostic-superuser", is_superuser=True, is_staff=True)
        self.staff = User.objects.create_user(username="diagnostic-staff", is_staff=True)
        self.token = UserWBToken.objects.create(
            user=self.superuser,
            token_name="Diagnostic cabinet",
            wb_api_token="diagnostic-api-token",
            seller_id="77",
            articul_numbers=[101, 102],
        )

    @patch("price_tools.views.run_wb_dom_diagnostic.apply_async")
    def test_only_superuser_can_start_diagnostic(self, apply_async_mock):
        self.client.force_authenticate(self.staff)
        forbidden = self.client.post(self.run_url, {"token_id": self.token.id}, format="json")
        self.assertEqual(forbidden.status_code, 403)

        apply_async_mock.return_value = SimpleNamespace(id="task-123")
        self.client.force_authenticate(self.superuser)
        with patch("price_tools.views.cache.set") as cache_set_mock:
            response = self.client.post(
                self.run_url,
                {"token_id": self.token.id},
                format="json",
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["task_id"], "task-123")
        apply_async_mock.assert_called_once_with(
            args=[self.superuser.id],
            kwargs={"token_id": self.token.id, "request_id": ANY},
            queue="automation", expires=300,
        )
        cache_set_mock.assert_called_once_with(
            "wb-dom-diagnostic-owner:task-123",
            self.superuser.id,
            timeout=3600,
        )

    @patch("price_tools.views.run_wb_dom_diagnostic.apply_async")
    def test_rejects_empty_or_inaccessible_cabinet(self, apply_async_mock):
        self.client.force_authenticate(self.superuser)

        empty = self.client.post(self.run_url, {}, format="json")
        invalid = self.client.post(self.run_url, {"token_id": 999999}, format="json")
        conflicting = self.client.post(
            self.run_url,
            {"token_id": self.token.id, "seller_id": "92041"},
            format="json",
        )
        invalid_seller = self.client.post(self.run_url, {"seller_id": "not-a-number"}, format="json")

        self.assertEqual(empty.status_code, 400)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(conflicting.status_code, 400)
        self.assertEqual(invalid_seller.status_code, 400)
        apply_async_mock.assert_not_called()

    @patch("price_tools.views.run_wb_dom_diagnostic.apply_async")
    @override_settings(WB_ISOLATED_PUBLIC_FIXTURES=False, PUBLIC_DATA_ACCESS_VERIFIED=False)
    def test_disabled_manual_seller_id_is_not_queued(self, apply_async_mock):
        self.client.force_authenticate(self.superuser)
        response = self.client.post(self.run_url, {"seller_id":"77"}, format="json")
        self.assertEqual(response.status_code,409)
        apply_async_mock.assert_not_called()

    @patch("price_tools.views.public_data_authorized", return_value=True)
    @patch("price_tools.views.run_wb_dom_diagnostic.apply_async")
    def test_manual_seller_id_can_start_diagnostic_without_token(self, apply_async_mock, _allowed):
        apply_async_mock.return_value = SimpleNamespace(id="task-seller")
        self.client.force_authenticate(self.superuser)

        response = self.client.post(self.run_url, {"seller_id": "92041"}, format="json")

        self.assertEqual(response.status_code, 202)
        apply_async_mock.assert_called_once_with(
            args=[self.superuser.id],
            kwargs={"seller_id": "92041", "request_id": ANY},
            queue="automation", expires=300,
        )

    @patch("price_tools.views.manual_storefront_enabled", return_value=True)
    @patch("price_tools.views.public_data_authorized", return_value=True)
    @patch("price_tools.views.run_wb_dom_diagnostic.apply_async")
    def test_public_demo_routes_only_manual_id_and_builds_its_own_url(self, send, _allowed, _enabled):
        send.return_value = SimpleNamespace(id="task-direct")
        self.client.force_authenticate(self.superuser)
        for value in ("0", "0123", "１２３", "1" * 31, "1?x", "../2", "https://example.org"):
            invalid = self.client.post(self.run_url, {"seller_id": value}, format="json")
            self.assertEqual(invalid.status_code, 400)
        send.assert_not_called()
        response = self.client.post(self.run_url, {
            "seller_id": "250215667", "public_url": "https://example.org",
        }, format="json")
        self.assertEqual(response.status_code, 202)
        send.assert_called_once_with(
            args=[self.superuser.id], queue="wb-manual", expires=300,
            kwargs={"request_id": ANY, "seller_id": "250215667",
                    "public_url": "https://www.wildberries.ru/seller/250215667"},
        )
        self.client.post(self.run_url, {"token_id": self.token.id, "public_url": "https://example.org"}, format="json")
        send.assert_called_with(
            args=[self.superuser.id], queue="automation", expires=300,
            kwargs={"token_id": self.token.id, "request_id": ANY},
        )

    @patch("price_tools.views.AsyncResult")
    @patch("price_tools.views.cache.get", return_value=None)
    def test_task_report_cannot_be_read_by_another_superuser(self, _cache_get_mock, async_result_mock):
        self.client.force_authenticate(self.superuser)

        response = self.client.get("/api/frontend/tools/public-data-check/tasks/unknown/")

        self.assertEqual(response.status_code, 404)
        async_result_mock.assert_not_called()

    @patch("price_tools.views.AsyncResult")
    @patch("price_tools.views.cache.get")
    def test_returns_completed_diagnostic_report(self, cache_get_mock, async_result_mock):
        self.client.force_authenticate(self.superuser)
        cache_get_mock.return_value = self.superuser.id
        async_result_mock.return_value = SimpleNamespace(
            state="SUCCESS",
            result={"success": True, "dom_opened": True, "attempts": [{"page_state": "product_cards_found"}]},
        )

        response = self.client.get("/api/frontend/tools/public-data-check/tasks/task-123/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["report"]["dom_opened"])
        self.assertEqual(response.json()["task_status"], "success")


class RepricerArticleRuleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="repricer-user")
        from accounts.models import Subscription
        from django.utils import timezone
        from datetime import timedelta
        Subscription.objects.create(user=self.user, plan="advanced", is_active=True,
                                    end_date=timezone.now()+timedelta(days=7))
        UserProfile.objects.create(user=self.user)
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token="repricer-test-token",
            articul_numbers=[101, 102],
        )

    def test_article_rules_are_built_from_token_database_list(self):
        rule = get_or_create_repricer_rule(self.user, self.token)

        serialized = serialize_repricer_rule(rule)

        self.assertEqual([item["article_id"] for item in serialized["articles"]], ["101", "102"])
        self.assertNotIn("rounding", serialized)
        self.assertEqual(RepricerArticleRule.objects.filter(rule=rule).count(), 2)

        self.token.articul_numbers = [102, 103]
        self.token.save(update_fields=["articul_numbers", "updated_at"])
        serialized = serialize_repricer_rule(rule)

        self.assertEqual([item["article_id"] for item in serialized["articles"]], ["102", "103"])

    def test_each_article_has_independent_price_settings(self):
        rule = get_or_create_repricer_rule(self.user, self.token)

        update_repricer_rule(
            rule,
            {
                "articles": [
                    {
                        "article_id": "101",
                        "strategy": "corridor",
                        "min_price": "111.11",
                        "max_price": "222.22",
                        "price_step": "1.23",
                    },
                    {
                        "article_id": "102",
                        "strategy": "raise_to_max",
                        "min_price": "333.33",
                        "max_price": "444.44",
                        "price_step": "4.56",
                    },
                ]
            },
        )

        first = RepricerArticleRule.objects.get(rule=rule, article_id="101")
        second = RepricerArticleRule.objects.get(rule=rule, article_id="102")
        self.assertEqual(first.min_price, Decimal("111.11"))
        self.assertEqual(first.max_price, Decimal("222.22"))
        self.assertEqual(first.price_step, Decimal("1.23"))
        self.assertEqual(second.strategy, "raise_to_max")
        self.assertEqual(second.min_price, Decimal("333.33"))
        self.assertEqual(second.max_price, Decimal("444.44"))
        self.assertEqual(second.price_step, Decimal("4.56"))

    @patch("price_tools.services.upload_reprice_task", return_value={"ok": True})
    @patch("price_tools.services.fetch_price_rows")
    def test_apply_uses_exact_dom_preview_without_second_source_read(self, fetch_mock, _upload_mock):
        rule = get_or_create_repricer_rule(self.user, self.token)
        article_rule = next(item for item in sync_repricer_article_rules(rule) if item.article_id == "101")
        article_rule.is_enabled = True
        article_rule.save(update_fields=["is_enabled", "updated_at"])
        rule.is_enabled = True
        rule.save(update_fields=["is_enabled", "updated_at"])
        prepared = {
            "price_source": "wb_dom",
            "price_source_error": "",
            "decisions": [
                {
                    "article_id": "101",
                    "old_price": 100.0,
                    "new_price": 105.0,
                    "old_base_price": 120.0,
                    "new_base_price": 126.0,
                    "discount": 16.67,
                    "decision": "DOM-предпросмотр",
                    "metrics": {},
                    "status": "ready",
                }
            ],
        }

        result = run_repricer_rule(rule, dry_run=False, prepared=prepared)

        self.assertEqual(result["price_source"], "wb_dom")
        self.assertEqual(result["status"], "processing")
        fetch_mock.assert_not_called()

    @patch("price_tools.services.fetch_price_rows")
    def test_scheduled_preview_consumes_rows_cached_by_current_parser_batch(self, fetch_mock):
        rule = get_or_create_repricer_rule(self.user, self.token)
        article_rule = next(item for item in sync_repricer_article_rules(rule) if item.article_id == "101")
        article_rule.is_enabled = True
        article_rule.save(update_fields=["is_enabled", "updated_at"])
        cache_repricer_rows(
            self.token,
            [
                {
                    "article": "101",
                    "product_name": "Товар",
                    "price": 120,
                    "discount": 10,
                    "discounted_price": 108,
                    "seller_base_price": 120,
                    "seller_discounted_price": 108,
                    "seller_discount": 10,
                    "seller_price_verified": True,
                    "status": "WB DOM seller",
                }
            ],
            source="wb_dom",
        )

        result = run_repricer_rule(rule, dry_run=True, use_cached_prices=True)

        self.assertEqual(result["price_source"], "wb_dom")
        self.assertEqual(result["decisions"][0]["article_id"], "101")
        self.assertEqual(result["decisions"][0]["old_price"], 108.0)
        fetch_mock.assert_not_called()

    @patch("price_tools.services.upload_reprice_task")
    def test_empty_or_skipped_parser_preview_is_never_marked_as_sent(self, upload_mock):
        rule = get_or_create_repricer_rule(self.user, self.token)
        rule.is_enabled = True
        rule.save(update_fields=["is_enabled", "updated_at"])

        result = run_repricer_rule(
            rule,
            dry_run=False,
            prepared={
                "decisions": [],
                "status": "skipped",
                "external_error": "Нет обновлённых цен после пакетного прохода",
                "price_source": "wb_dom",
                "price_source_error": "scheduled_price_cache_missing",
            },
        )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["decisions"], [])
        upload_mock.assert_not_called()

    def test_applied_demo_price_can_be_rolled_back_once(self):
        self.token.wb_api_token = "demo-wb-token-repricer-rollback"
        self.token.save(update_fields=["wb_api_token", "updated_at"])
        workspace = get_or_create_personal_workspace(self.user)
        cabinet = sync_token_catalog(self.token)
        policy = AutomationPolicy.objects.create(
            workspace=workspace,
            cabinet=cabinet,
            automation_type="repricer",
            kill_switch=False,
        )
        get_or_create_repricer_rule(self.user, self.token)
        run = AutomationRun.objects.create(
            policy=policy,
            actor=self.user,
            entity_id="101",
            before={"price": 100, "base_price": 120, "discount": 16},
            after={"price": 105, "base_price": 126, "discount": 16},
            status="applied",
            can_rollback=True,
        )

        result = execute_repricer_rollback.run(run.id, self.user.id)

        run.refresh_from_db()
        self.assertTrue(result["success"])
        self.assertFalse(run.can_rollback)
        self.assertTrue(AutomationRun.objects.filter(rollback_of=run, status="rolled_back").exists())
        self.assertTrue(RepricerLog.objects.filter(article_id="101", decision__startswith="rollback").exists())
