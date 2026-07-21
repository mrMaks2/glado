from decimal import Decimal
import time
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call, patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from accounts.models import UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from common import wb_dom_parser
from common.wb_dom_parser import WBDOMPageNotReady
from workspaces.models import AutomationPolicy, AutomationRun
from workspaces.services import get_or_create_personal_workspace

from .models import RepricerArticleRule, RepricerLog
from .services import (
    decide_reprice,
    fetch_dom_price_rows,
    fetch_price_rows,
    fetch_wb_prices_api_rows,
    get_or_create_repricer_rule,
    known_articles,
    resolve_cabinet_dom_seller_id,
    run_repricer_rule,
    serialize_repricer_rule,
    update_repricer_rule,
)
from .tasks import execute_repricer_rollback, run_wb_dom_diagnostic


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
        dom_mock.assert_called_once_with(ANY, self.token)
        self.assertEqual(api_mock.call_args.args[1], ["102"])

    @patch("price_tools.services.parse_wb_dom_prices")
    @patch("price_tools.services.product_names", return_value={})
    @patch("price_tools.services.resolve_cabinet_dom_seller_id", return_value="92041")
    def test_dom_parser_receives_only_the_cabinet_seller(self, _seller_mock, _names_mock, parser_mock):
        parser_mock.return_value = {"101": {"article": "101", "price": 100}}

        rows = fetch_dom_price_rows(SimpleNamespace(), self.token)

        self.assertEqual(rows[0]["article"], "101")
        parser_mock.assert_called_once_with(seller_id="92041")

    @patch("price_tools.services.requests.get")
    @patch("price_tools.services.normalized_article_ids", return_value=["101", "102"])
    def test_public_seller_is_resolved_from_the_cabinet_catalog(self, _articles_mock, request_mock):
        token = SimpleNamespace(id=7, seller_id="cabinet-uuid", wb_api_token="token")
        request_mock.return_value.json.return_value = {
            "products": [
                {"id": 101, "supplierId": 92041},
                {"id": 102, "supplierId": 92041},
            ]
        }

        seller_id = resolve_cabinet_dom_seller_id(token)

        self.assertEqual(seller_id, "92041")
        self.assertEqual(request_mock.call_args.kwargs["params"]["nm"], "101;102")

    @patch("price_tools.services.requests.get")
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
        dom_mock.side_effect = WBDOMPageNotReady("wb_page_stuck_loading")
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
        token = SimpleNamespace(articul_numbers=[101, "102", 101])

        articles = known_articles(SimpleNamespace(), token, {"article_ids": ["999"]})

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
        )

        result = decide_reprice(
            {
                "article": "101",
                "price": "100.00",
                "discounted_price": "100.00",
                "discount": 0,
            },
            article_rule,
            {},
        )

        self.assertEqual(result["new_price"], Decimal("123.45"))
        self.assertEqual(result["new_base_price"], Decimal("123.45"))


class WBDOMParserLifecycleTests(SimpleTestCase):
    @patch("common.wb_dom_parser.random.choice", side_effect=lambda values: values[0])
    @patch("common.wb_dom_parser.chromium_version", return_value="150.0.7871.124")
    @patch("common.wb_dom_parser.UserAgent")
    def test_user_agent_rotates_for_each_new_browser_session(
        self,
        user_agent_class_mock,
        _version_mock,
        _choice_mock,
    ):
        user_agent_class_mock.return_value = SimpleNamespace(
            chrome=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
            ),
            edge=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
            ),
            random="",
        )

        with patch.object(wb_dom_parser, "_last_user_agent", ""):
            first = wb_dom_parser.get_user_agent()
            second = wb_dom_parser.get_user_agent()

        self.assertIn("Windows NT 10.0", first)
        self.assertIn("Chrome/150.0.0.0", first)
        self.assertIn("X11; Linux x86_64", second)
        self.assertIn("Chrome/150.0.0.0", second)
        self.assertIn("Edg/150.0.0.0", second)
        self.assertEqual(user_agent_class_mock.call_count, 2)
        user_agent_class_mock.assert_called_with(
            browsers=["Chrome", "Edge"],
            os=["Windows", "Linux"],
            platforms=["desktop"],
        )

    @patch("common.wb_dom_parser._deadline_sleep")
    @patch("common.wb_dom_parser.close_browser")
    @patch("common.wb_dom_parser._parse_wb_dom_prices_once")
    @patch("common.wb_dom_parser.make_browser")
    def test_transient_failure_retries_in_a_fresh_browser_and_closes_both(
        self,
        make_browser_mock,
        parse_mock,
        close_browser_mock,
        _sleep_mock,
    ):
        first_page = MagicMock(name="first_page")
        second_page = MagicMock(name="second_page")
        make_browser_mock.side_effect = [first_page, second_page]
        parse_mock.side_effect = [
            wb_dom_parser.WBDOMPageNotReady("wb_page_stuck_loading"),
            {"101": {"article": "101", "price": 100}},
        ]

        rows = wb_dom_parser.parse_wb_dom_prices(seller_id="77", max_retries=1)

        self.assertEqual(rows["101"]["price"], 100)
        self.assertEqual(make_browser_mock.call_count, 2)
        self.assertEqual(close_browser_mock.call_args_list, [call(first_page), call(second_page)])

    @patch("common.wb_dom_parser._deadline_sleep")
    @patch("common.wb_dom_parser.close_browser")
    @patch("common.wb_dom_parser._parse_wb_dom_prices_once")
    @patch("common.wb_dom_parser.make_browser")
    def test_block_page_fails_fast_with_a_typed_error_for_api_fallback(
        self,
        make_browser_mock,
        parse_mock,
        close_browser_mock,
        _sleep_mock,
    ):
        pages = [MagicMock(name="first_page"), MagicMock(name="second_page")]
        make_browser_mock.side_effect = pages
        parse_mock.side_effect = wb_dom_parser.WBDOMPageNotReady("wb_block_page")

        with patch.object(wb_dom_parser, "_dom_blocked_until", 0):
            with self.assertRaisesMessage(wb_dom_parser.WBDOMPageNotReady, "wb_block_page"):
                wb_dom_parser.parse_wb_dom_prices(seller_id="77", max_retries=1)

        self.assertEqual(close_browser_mock.call_args_list, [call(pages[0])])
        self.assertEqual(make_browser_mock.call_count, 1)

    @patch("common.wb_dom_parser._remove_ephemeral_profile")
    @patch("common.wb_dom_parser._reap_browser_processes")
    @patch("common.wb_dom_parser._browser_profile_from_page", return_value="/tmp/DrissionPage/userData/1234")
    @patch("common.wb_dom_parser.browser_profile_path", return_value="")
    def test_close_browser_forces_shutdown_reaps_children_and_removes_profile(
        self,
        _configured_profile_mock,
        _profile_mock,
        reap_mock,
        remove_profile_mock,
    ):
        page = MagicMock()
        page._glado_browser_process_ids = {101, 102}

        wb_dom_parser.close_browser(page)

        page.quit.assert_called_once_with(timeout=1.0, force=True, del_data=True)
        reap_mock.assert_called_once_with({101, 102})
        remove_profile_mock.assert_called_once_with("/tmp/DrissionPage/userData/1234")

    @patch("common.wb_dom_parser.ChromiumOptions")
    @patch("common.wb_dom_parser.find_browser_path", return_value="")
    def test_default_browser_reuses_a_bounded_glado_profile(self, _browser_path_mock, options_class_mock):
        options = options_class_mock.return_value
        with patch.dict(
            "os.environ",
            {"CHROME_USER_DATA_DIR": "", "WB_BROWSER_PROFILE_DIR": ""},
            clear=False,
        ):
            wb_dom_parser.get_chromium_options()

        arguments = [item.args[0] for item in options.set_argument.call_args_list]
        self.assertTrue(any(argument.endswith("glado-wb-browser-profile") for argument in arguments))
        self.assertIn("--disk-cache-size=16777216", arguments)
        self.assertIn("--media-cache-size=8388608", arguments)
        options.auto_port.assert_called_once_with()

    @patch("common.wb_dom_parser.chromium_version", return_value="150.0.7871.124")
    def test_browser_identity_keeps_user_agent_and_client_hints_consistent(self, _version_mock):
        page = MagicMock()
        user_agent = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/150.0.0.0 Safari/537.36 Edg/150.0.0.0"
        )

        wb_dom_parser.setup_browser_identity(page, user_agent)

        _, kwargs = page.run_cdp.call_args
        self.assertEqual(kwargs["userAgent"], user_agent)
        self.assertEqual(kwargs["platform"], "Win32")
        self.assertEqual(kwargs["userAgentMetadata"]["platform"], "Windows")
        self.assertIn(
            {"brand": "Microsoft Edge", "version": "150"},
            kwargs["userAgentMetadata"]["brands"],
        )


class WBDOMParserPageStateTests(SimpleTestCase):
    def page_with_body(self, text):
        page = MagicMock()
        page.eles.return_value = []
        page.ele.return_value = SimpleNamespace(text=text)
        return page

    def test_loading_seller_page_is_retryable_instead_of_looking_empty(self):
        page = self.page_with_body("Загружаем товары")
        with patch.dict("os.environ", {"WB_DOM_INITIAL_WAIT": "0", "WB_DOM_CARD_WAIT": "0"}, clear=False):
            with self.assertRaisesMessage(wb_dom_parser.WBDOMPageNotReady, "wb_page_stuck_loading"):
                wb_dom_parser.parse_seller_page(page, "77", deadline=time.monotonic() + 5)

    def test_confirmed_empty_seller_page_stays_a_valid_empty_result(self):
        page = self.page_with_body("У продавца пока нет товаров")
        with patch.dict("os.environ", {"WB_DOM_INITIAL_WAIT": "0", "WB_DOM_CARD_WAIT": "0"}, clear=False):
            rows = wb_dom_parser.parse_seller_page(page, "77", deadline=time.monotonic() + 5)

        self.assertEqual(rows, {})

    @patch("common.wb_dom_parser.parse_seller_page")
    def test_parser_reads_articles_and_prices_only_from_seller_page(self, seller_mock):
        seller_mock.return_value = {"101": {"article": "101", "price": 100}}

        rows = wb_dom_parser._parse_wb_dom_prices_once(
            MagicMock(),
            seller_id="77",
            deadline=time.monotonic() + 5,
        )

        self.assertEqual(rows["101"]["price"], 100)
        seller_mock.assert_called_once()

    def test_wb_retry_countdown_is_respected(self):
        self.assertEqual(
            wb_dom_parser.retry_after_seconds("Подозрительная активность. Новая попытка через 00:41"),
            41,
        )


class WBDOMDiagnosticTests(SimpleTestCase):
    @patch("common.wb_dom_parser._deadline_sleep")
    @patch("common.wb_dom_parser.close_browser")
    @patch(
        "common.wb_dom_parser.page_dom_diagnostics",
        return_value={
            "dom_accessible": True,
            "dom_opened": True,
            "page_state": "product_cards_found",
            "user_agent": "diagnostic-ua",
        },
    )
    @patch("common.wb_dom_parser._parse_wb_dom_prices_once")
    @patch("common.wb_dom_parser.make_browser")
    def test_returns_bounded_structured_report_for_real_parser_run(
        self,
        make_browser_mock,
        parse_mock,
        _snapshot_mock,
        close_browser_mock,
        _sleep_mock,
    ):
        page = MagicMock()
        make_browser_mock.return_value = page
        parse_mock.return_value = {"101": {"article": "101", "price": 100}}

        report = wb_dom_parser.diagnose_wb_dom(seller_id="77", max_retries=0)

        self.assertTrue(report["success"])
        self.assertTrue(report["dom_opened"])
        self.assertEqual(report["rows_count"], 1)
        self.assertEqual(report["rows"][0]["article"], "101")
        self.assertEqual(report["attempts"][0]["page_state"], "product_cards_found")
        close_browser_mock.assert_called_once_with(page)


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
        diagnose_mock.assert_called_once_with(seller_id="77")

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

class WBDOMDiagnosticAPITests(TestCase):
    run_url = "/api/frontend/tools/parser-diagnostics/run/"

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
            queue="browser",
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

        self.assertEqual(empty.status_code, 400)
        self.assertEqual(invalid.status_code, 400)
        apply_async_mock.assert_not_called()

    @patch("price_tools.views.AsyncResult")
    @patch("price_tools.views.cache.get", return_value=None)
    def test_task_report_cannot_be_read_by_another_superuser(self, _cache_get_mock, async_result_mock):
        self.client.force_authenticate(self.superuser)

        response = self.client.get("/api/frontend/tools/parser-diagnostics/tasks/unknown/")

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

        response = self.client.get("/api/frontend/tools/parser-diagnostics/tasks/task-123/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["report"]["dom_opened"])
        self.assertEqual(response.json()["task_status"], "success")


class RepricerArticleRuleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="repricer-user")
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
        self.assertEqual(result["status"], "sent")
        fetch_mock.assert_not_called()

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
