from decimal import Decimal as D
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from django.contrib.auth.models import User
from api_tokens.models import UserWBToken
from statistics_app.models import Statics
from unit_economics.models import ProductCost

from .services import cost_map_for_articles, decimal_number, decide_reprice, fetch_wb_prices_api_rows


class RepricerMethodologyTests(SimpleTestCase):
    def test_change_limit_does_not_claim_target_margin_was_achieved(self):
        rule = NS(strategy="target_margin", min_price=D(0), max_price=D(1000),
                  max_change_percent=D(10), target_margin=D(20), minimum_profit=D(0),
                  price_step=D(1), keep_discount=False, include_ad_cost=False)
        result = decide_reprice(
            {"article": "101", "seller_price_verified": True, "seller_discounted_price": 700,
             "seller_base_price": 700, "seller_discount": 0}, rule,
            {"101": {"direct_cost": D(500), "tax_rate": 6, "commission_rate": 14}},
        )
        # 500/(1-.20-.20)=833.33..., but the next step cannot exceed 700*1.10.
        self.assertEqual(result["new_price"], D(770))
        self.assertEqual(result["metrics"]["projected_profit"], 116)
        self.assertFalse(result["metrics"]["target_margin_achieved"])
        self.assertIn("not reached", result["decision"])

    def test_invalid_or_nonfinite_money_cannot_silently_change_a_rule(self):
        for value in ("NaN", "Infinity", "-Infinity", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                decimal_number(value)

    @patch("price_tools.services.wb_request")
    def test_heterogeneous_size_prices_require_manual_control(self, request):
        request.return_value = {"data": {"listGoods": [
            {"nmID": 101, "discount": 0, "sizes": [{"price": 100}, {"price": 200}]},
            {"nmID": 102, "discount": 0, "sizes": [{"price": 100}, {"price": "100.00"}]},
        ]}}
        rows = fetch_wb_prices_api_rows(NS(wb_api_token="synthetic-test"), ["101", "102"])
        self.assertFalse(rows[0]["seller_price_verified"])
        self.assertTrue(rows[0]["size_prices_differ"])
        self.assertTrue(rows[1]["seller_price_verified"])


class RepricerSpendProvenanceTests(TestCase):
    def test_allocated_legacy_spend_is_not_accepted_as_observed_unit_ad_cost(self):
        user=User.objects.create_user(username='repricer-money-source')
        token=UserWBToken.objects.create(user=user,wb_api_token='demo-wb-token-cost-source')
        ProductCost.objects.create(user=user,token=token,article_number='101',cost_price=10)
        row=Statics.objects.create(user=user,token=token,article_number_WB='101',
            date=timezone.localdate()-timedelta(days=1),adv_expenses=D('12.34'),buyouts_num=1)
        self.assertIsNone(cost_map_for_articles(user,['101'],token=token)['101']['ad_cost'])
        row.ad_spend_source='wb_campaign_sku'; row.save(update_fields=['ad_spend_source'])
        self.assertEqual(cost_map_for_articles(user,['101'],token=token)['101']['ad_cost'],D('12.34'))
