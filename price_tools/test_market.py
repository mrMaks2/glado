from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from api_tokens.models import UserWBToken
from common.wb_dom_parser import WBDOMParserError
from . import market, services
from .models import RepricerLog
from .tasks import execute_repricer_run


def quote(amount, label="с WB Кошельком"):
    return {"price": 4800, "discounted_price": amount, "price_text": f"РАСПРОДАЖА {amount} ₽ 4 800 ₽ {label}"}


def seller(sku):
    return {"article": str(sku), "seller_base_price": 1250, "seller_discount": 20,
            "seller_discounted_price": 1000, "seller_price_verified": True,
            "seller_checked_at": timezone.now().isoformat(), "status": "WB Prices API"}


def rule(strategy="wallet", **changes):
    defaults = dict(article_id="101", strategy=strategy, min_price=D(700), max_price=D(1300),
                    minimum_profit=D(0), price_step=D(10), keep_discount=True, include_ad_cost=False,
                    max_change_percent=D(10), market={"target": 840, "tolerance": 1})
    return NS(**{**defaults, **changes})


class MarketMathTests(SimpleTestCase):
    def setUp(self):
        self.row = seller(101)
        self.now = timezone.now().isoformat()
        self.row["market"] = {"seller_id": "9001", "wallet": {"price": 800, "observed_at": self.now}}

    def test_wallet_goal_uses_only_seller_price_as_the_update_basis(self):
        result = services.decide_reprice(self.row, rule(), {})
        self.assertEqual(result["new_price"], D("1050.40"))
        self.assertEqual(result["metrics"]["wallet_estimate"], 840.32)
        self.assertEqual(services.build_price_upload_payload([result]),
                         {"data": [{"nmID": 101, "price": 1313, "discount": 20}]})

    def test_caps_and_tolerance(self):
        result = services.decide_reprice(self.row, rule(market={"target": 980, "tolerance": 0}), {})
        self.assertEqual(result["new_price"], 1100)
        self.assertTrue(result["metrics"]["constrained"])
        result = services.decide_reprice(self.row, rule(market={"target": 799, "tolerance": 1}), {})
        self.assertEqual(services.build_price_upload_payload([result]), {"data": []})

    def test_missing_stale_unverified_and_different_sizes_never_change_a_price(self):
        stale = (timezone.now() - timedelta(minutes=11)).isoformat()
        for change in ({"market": {}}, {"market": {"wallet": {"price": 800, "observed_at": stale}}},
                       {"seller_checked_at": stale}, {"seller_price_verified": False}, {"size_prices_differ": True},
                       {"seller_base_price": 10}, {"seller_discounted_price": None}):
            with self.subTest(change=change):
                decision = services.decide_reprice({**self.row, **change}, rule(), {})
                self.assertEqual(decision["status"], "skipped")
                self.assertFalse(services.build_price_upload_payload([decision])["data"])

    def test_peer_min_median_max_and_offsets(self):
        peers = [{"seller_id": "9002", "article_id": str(i)} for i in [201, 202, 203]]
        self.row["market"]["peers"] = [{**p, "price": v, "observed_at": self.now}
                                      for p, v in zip(peers, (820, 900, 830))]
        for basis, position, unit, expected in (("min", "below", "rub", 810),
                                                ("median", "match", "rub", 830),
                                                ("max", "below", "percent", 810),
                                                ("median", "above", "percent", 913)):
            config = dict(competitors=peers, tolerance=0, position=position, unit=unit, benchmark=basis)
            item = rule("competitors", market=config)
            decision = services.decide_reprice(self.row, item, {})
            self.assertEqual(decision["metrics"]["wallet_target"], expected)
        self.row["market"]["peers"].pop()
        self.assertEqual(services.decide_reprice(self.row, item, {})["status"], "skipped")

    def test_competitor_config_rejects_self_duplicates_invalid_ids_and_unbounded_step(self):
        good = {"seller_id": "9002", "article_id": "201"}
        for peers in ([], [good, good], [{**good, "seller_id": "9001"}], [{**good, "article_id": "101"}],
                      [{**good, "seller_id": "../other"}], [good] * 11):
            with self.assertRaises(ValidationError):
                market.normalize("competitors", {"competitors": peers}, article="101", own_seller="9001",
                                 step=10, floor=1, ceiling=1000, enabled=True)
        with self.assertRaises(ValidationError):
            market.normalize("competitors", {"unit": "percent", "position": "below", "competitors": [good]},
                             article="101", own_seller="9001", step=101, floor=1, ceiling=1000, enabled=True)

    def test_no_wallet_marker_no_wallet_price(self):
        self.assertIsNone(market.quote(quote(850, "со скидкой"), self.now))
        self.assertIsNone(market.quote({**quote(850), "discounted_price": 4800}, self.now))
        self.assertEqual(market.quote(quote(850), self.now)["price"], 850)

    @patch("accounts.usage.public_data_authorized", return_value=True)
    @patch("price_tools.market.parse_wb_dom_prices")
    def test_one_call_per_seller_for_all_selected_articles(self, parse, _allowed):
        token = object()
        peer = {"seller_id": "9002", "article_id": "201"}
        items = [rule("competitors", article_id=sku, market={"competitors": [peer]}) for sku in ("101", "102")]
        parse.side_effect = [{"101": quote(800), "102": quote(822)}, {"201": quote(820), "202": quote(200)}]
        data = market.collect(token, "9001", items, [seller(101), seller(102)])
        self.assertEqual([x.kwargs["seller_id"] for x in parse.call_args_list], ["9001", "9002"])
        self.assertEqual([x.kwargs["article_ids"] for x in parse.call_args_list], [["101", "102"], ["201"]])
        self.assertEqual([x["market"]["peers"][0]["price"] for x in data], [820, 820])
        self.assertNotIn("price_text", str(data))

    @patch("accounts.usage.public_data_authorized", return_value=True)
    @patch("price_tools.market.parse_wb_dom_prices", side_effect=WBDOMParserError("wb_block_page"))
    def test_denial_stops_competitor_visits(self, parse, _allowed):
        item = rule("competitors", market={"competitors": [{"seller_id": "9002", "article_id": "201"}]})
        data = market.collect(object(), "9001", [item], [seller(101)])
        self.assertEqual(parse.call_count, 1)
        self.assertIn("ограничил", data[0]["market"]["error"])
        self.assertEqual(services.decide_reprice(data[0], item, {})["status"], "skipped")


class MarketWorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="market-tests")
        from accounts.models import Subscription
        from django.utils import timezone
        from datetime import timedelta
        Subscription.objects.create(user=self.user, plan="advanced", is_active=True,
                                    end_date=timezone.now()+timedelta(days=7))
        self.token = UserWBToken.objects.create(user=self.user, wb_api_token="only-local", seller_id="9001",
                                               articul_numbers=[101, 102])
        self.rule = services.get_or_create_repricer_rule(self.user, self.token)
        self.item = dict(article_id="101", is_enabled=True, strategy="wallet", min_price=750, max_price=1250,
                         market={"target": 840, "tolerance": 1})
        self.save = self.enterContext(patch("price_tools.services.plan_limit", return_value=500))
        self.rule = services.update_repricer_rule(self.rule, {"is_enabled": True, "articles": [self.item]})
        self.enterContext(patch("accounts.usage.public_data_authorized", return_value=True))
        self.parse = self.enterContext(patch("price_tools.market.parse_wb_dom_prices", return_value={"101": quote(800)}))
        self.api = self.enterContext(patch("price_tools.services.fetch_wb_prices_api_rows", return_value=[seller(101)]))

    def test_only_enabled_articles_are_requested_and_history_is_reproducible(self):
        preview = services.run_repricer_rule(self.rule)
        self.api.assert_called_once_with(self.token, ["101"], max_articles=None, fresh=True)
        self.assertEqual(preview["decisions"][0]["metrics"]["wallet_target"], 840)
        self.assertEqual(RepricerLog.objects.get().metrics["storefront"]["wallet"]["price"], 800)

    def test_interval_is_opt_in_and_does_not_repeat_at_the_next_hour(self):
        self.assertEqual(services.scheduled_articles(self.token), [])
        self.rule = services.update_repricer_rule(self.rule, {"market_interval": 6})
        due = services.scheduled_articles(self.token)
        self.assertEqual(len(due), 1)
        services.fetch_rule_quotes(self.token, due, scheduled=True)
        self.assertEqual(services.scheduled_articles(self.token), [])
        self.assertEqual(self.parse.call_count, 1)
        with self.assertRaises(ValidationError):
            services.update_repricer_rule(self.rule, {"storefront_id": "9002"})

    def test_selection_not_limited_to_first_120(self):
        self.token.articul_numbers = list(range(1, 1501))
        self.token.save(update_fields=["articul_numbers"])
        services.fetch_rule_quotes(self.token, [rule("corridor", article_id="1499")])
        self.api.assert_called_once_with(self.token, ["1499"], max_articles=None, fresh=True)
        self.parse.assert_not_called()

    def test_confirmation_reuses_one_snapshot_once_and_rejects_changed_settings(self):
        for name in ("ensure_token_role", "policy_for_token", "ensure_automation_allowed",
                     "latest_repricer_logs", "workspace_billing_user"):
            self.enterContext(patch("price_tools.tasks." + name, return_value=None))
        self.enterContext(patch("price_tools.tasks.record_automation_run", return_value=NS(id=17)))
        self.enterContext(patch("price_tools.tasks.usage_summary", return_value={}))
        upload = self.enterContext(patch("price_tools.services.upload_reprice_task", return_value={}))
        def execute(**kw):
            return execute_repricer_run.run(self.rule.pk, self.user.pk, **kw)
        first = execute()
        self.assertTrue(first["success"])
        services.update_repricer_rule(self.rule, {"market_interval": 12})
        self.assertFalse(execute(dry_run=False, confirmed=True, preview_id=first["preview_id"])["success"])
        second = execute()
        opts = dict(dry_run=False, confirmed=True, preview_id=second["preview_id"])
        self.assertTrue(execute(**opts)["success"])
        self.assertFalse(execute(**opts)["success"])
        self.assertEqual(self.parse.call_count, 2)
        upload.assert_called_once()
