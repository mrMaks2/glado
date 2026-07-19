from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from accounts.models import UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from workspaces.models import AutomationPolicy, AutomationRun
from workspaces.services import get_or_create_personal_workspace

from .models import RepricerArticleRule, RepricerLog
from .services import (
    decide_reprice,
    fetch_price_rows,
    fetch_wb_prices_api_rows,
    get_or_create_repricer_rule,
    known_articles,
    run_repricer_rule,
    serialize_repricer_rule,
    update_repricer_rule,
)
from .tasks import execute_repricer_rollback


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
