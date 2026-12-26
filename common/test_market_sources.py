"""No external connections. Transport calls are counted at the last boundary."""
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import nullcontext

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from common import wb_dom_access, wb_dom_parser as dom
from common.wb_dom_diagnostics import diagnose_wb_dom, page_dom_diagnostics
from price_tools.services import resolve_cabinet_dom_seller_id
from search_tools.services import _search_page
from glado_project.celery import app


@patch.dict(os.environ, WB_SIMULATOR_URL="")
@override_settings(DEBUG=True, PUBLIC_DATA_ACCESS_VERIFIED=True,
                   PARSER_BILLING_CAP_VERIFIED=True, EXTERNAL_MONTHLY_BUDGET_KOPECKS=30000)
class MarketBoundaries(SimpleTestCase):
    @override_settings(PARSER_RUN_RESERVE_KOPECKS=1)
    def test_independent_permissions_and_source_stops(self):
        from accounts.usage import public_data_authorized, stop_public_source
        cache.clear()
        self.addCleanup(cache.clear)
        sources = ("storefront","search")
        for allowed in ((),sources[:1],sources[1:],sources):
            with patch("accounts.usage.REVIEWED_SOURCES", frozenset(allowed)):
                self.assertEqual(tuple(s for s in sources if public_data_authorized(s)),allowed)
        with patch("accounts.usage.REVIEWED_SOURCES", frozenset(sources)):
            stop_public_source("search")
            self.assertFalse(public_data_authorized("search"))
            self.assertTrue(public_data_authorized("storefront"))

    def test_api_miss_never_probes_card(self):
        with patch("price_tools.services.resolve_wb_seller_id", return_value=""), \
                patch("price_tools.services.normalized_article_ids", return_value=["101"]), \
                patch("requests.get") as get:
            resolve_cabinet_dom_seller_id(SimpleNamespace(id=9, seller_id=""))
            get.assert_not_called()

    def test_no_actor_or_source_no_network(self):
        with patch.object(dom,"make_browser") as make, patch.object(dom,"parse_seller_page",return_value={}) as visit:
            diagnose_wb_dom(seller_id="37")
            wb_dom_access.parse_wb_dom_prices_batch(["37"])
            with self.assertRaises(dom.WBDOMParserError):
                wb_dom_access.parse_wb_dom_prices(seller_id="37")
            make.assert_not_called()
            visit.assert_not_called()
        session = Mock()
        session.get.return_value.status_code = 403
        with self.assertRaises(ValueError):
            _search_page(session,"fixture",1,"-1")
        session.get.assert_not_called()

    def test_low_level_navigation_needs_reservation(self):
        page = Mock()
        with patch.object(dom,"wait_for_seller_dom",return_value=({}, "empty")):
            with self.assertRaises(dom.WBDOMParserError):
                dom.parse_seller_page(page,"37")
        page.get.assert_not_called()

    def test_denial_never_retried_and_full_cooldown_shared(self):
        for status in (401,403,498,429):
            with self.subTest(status=status), patch("search_tools.services.parser_allowance",side_effect=lambda *a,**kw:nullcontext({})), patch("search_tools.services.time.sleep"):
                cache.clear()
                self.addCleanup(cache.clear)
                session = Mock()
                session.get.return_value = Mock(status_code=status,headers={"Retry-After":"120"})
                with self.assertRaises(ValueError):
                    _search_page(session,"fixture",1,"-1")
                self.assertEqual(session.get.call_count,1)
                if status == 429:
                    with self.assertRaisesRegex(ValueError,"1[12][0-9]"):
                        _search_page(session,"fixture",2,"-1")
                    self.assertEqual(session.get.call_count,1)

    def test_actual_router_without_optional_worker(self):
        for name in ("price_tools.tasks.execute_repricer_run","price_tools.tasks.reconcile_repricer_upload",
                     "price_tools.tasks.execute_repricer_rollback","ab_tests.tasks.process_ab_test_state",
                     "search_tools.tasks.execute_seo_tracker", "price_tools.tasks.run_hourly_repricer",
                     "ab_tests.tasks.process_due_ab_tests", "search_tools.tasks.process_enabled_seo_trackers"):
            with self.subTest(task=name):
                self.assertEqual(app.amqp.router.route({},name)["queue"].name,"automation")


@patch.dict(os.environ, WB_SIMULATOR_URL="")
class BasicContracts(SimpleTestCase):
    def test_orders_and_csv_intervals(self):
        from common.wb_api import basic_rate_limit_interval
        for url, seconds in [
            ("https://statistics-api.wildberries.ru/api/v1/supplier/orders", 10800),
            ("https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/1", 3600),
        ]:
            with self.subTest(url=url):
                self.assertEqual(basic_rate_limit_interval(url, 1), seconds)

    @patch("common.wb_api.cache.add", return_value=False)
    def test_busy_shared_limiter_never_opens_local_slot(self, _lock):
        from common.wb_api import reserve_wb_api_slot
        self.assertGreater(reserve_wb_api_slot("https://statistics-api.wildberries.ru/api/v1/supplier/orders","synthetic",lock_timeout=.1),0)

    def test_stock_reports_do_not_fall_back_to_retired_method(self):
        from leftovers.warehouse import load_report
        with patch("leftovers.warehouse.wb_request") as request:
            with self.assertRaisesMessage(ValueError, "Базов"):
                load_report("", 0, [101])
            request.assert_not_called()
        from common.wb_transport import wb_transport_url
        with patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_PRODUCTION="1", GLADO_WB_READ="true"), \
                patch("common.wb_api.validate_glado_wb_token"):
            for url in [
                "https://statistics-api.wildberries.ru/api/v1/supplier/stocks",
                "https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/wb-warehouses",
            ]:
                with self.assertRaises(ValueError):
                    wb_transport_url(url, "synthetic")

    def test_block_page_with_wrapped_text(self):
        for separator in ("\n", "\\n"):
            page = Mock()
            page.run_js.return_value = {"bodyText": "Подтвердите, что" + separator + "вы не робот. captcha"}
            self.assertEqual(page_dom_diagnostics(page)["page_state"], "wb_block_page")

    @patch.dict(os.environ, GLADO_PRODUCTION="1", GLADO_WB_READ="true", GLADO_WB_WRITE="false")
    @patch("common.wb_api.validate_glado_wb_token")
    def test_get_mutations_and_recommendations_have_independent_gates(self, validate):
        from common.wb_transport import wb_transport_url, simulator_url
        base = "https://advert-api.wildberries.ru"
        for path in ("/adv/v0/start", "/adv/v0/pause", "/api/advert/v1/bids", "/unknown"):
            with self.assertRaises(ValueError):
                wb_transport_url(base+path, "synthetic")
        url = base+"/api/advert/v0/bids/recommendations"
        self.assertEqual(wb_transport_url(url, "synthetic"), url)
        with patch.dict(os.environ, WB_SIMULATOR_URL="http://wb-simulator"):
            with self.assertRaises(ValueError):
                simulator_url()
