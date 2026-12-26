from datetime import date
from decimal import Decimal as D
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from api_tokens.models import UserWBToken
from .daily_statistics import daily_article_statistics
from .models import Statics


def campaign_rows():
    return [{'advertId':1,'days':[{'date':'2026-12-01','apps':[{'nms':[
        {'nmId':101,'views':100,'clicks':10,'atbs':4,'orders':2,'sum':'12.34','sum_price':'123.45'},
        {'nmId':102,'views':900,'clicks':30,'atbs':5,'orders':3,'sum':'87.66','sum_price':'876.55'},
    ]}]}]}]


class DailyMoneySourceTests(SimpleTestCase):
    def test_sku_expense_is_not_allocated_from_campaign_cash_by_views(self):
        result=daily_article_statistics(campaign_rows(),{1:{}},{},[],101,'2026-12-01',{(1,'2026-12-01'):1000})
        self.assertEqual(result['adv_expenses'],D('12.34'))
        self.assertEqual(result['cost_AYK'],D('12.34'))
        self.assertEqual(result['orders_sum_PK'],D('123.45'))
        self.assertEqual(result['ad_spend_source'],'wb_campaign_sku')

    def test_unknown_sku_expense_is_not_replaced_with_cash_or_zero(self):
        rows=campaign_rows(); del rows[0]['days'][0]['apps'][0]['nms'][0]['sum']
        result=daily_article_statistics(rows,{1:{}},{},[],101,'2026-12-01',{(1,'2026-12-01'):1000})
        self.assertIsNone(result['adv_expenses'])
        self.assertEqual(result['ad_spend_source'],'missing')

    def test_missing_campaign_response_cannot_report_zero_spend(self):
        report=[{'dt':'2026-12-01','nmID':101,'openCardCount':10,'addToCartCount':1,'ordersCount':1,'ordersSumRub':'99.99'}]
        result=daily_article_statistics([],{1:{}},{},report,101,'2026-12-01',{})
        self.assertIsNone(result['adv_expenses'])
        self.assertEqual(result['total_sum_orders'],D('99.99'))

    def test_buyout_only_day_can_be_preserved_without_fabricated_funnel(self):
        result=daily_article_statistics([],{}, {},[],101,'2026-12-01',{},sales_present=True)
        self.assertIsNotNone(result)
        self.assertIsNone(result['total_num_orders'])

    def test_row_permutation_preserves_sku_observations(self):
        rows=campaign_rows(); first=daily_article_statistics(rows,{1:{}},{},[],101,'2026-12-01',{})
        rows[0]['days'][0]['apps'][0]['nms'].reverse()
        self.assertEqual(daily_article_statistics(rows,{1:{}},{},[],101,'2026-12-01',{}),first)


class StoredMoneyPrecisionTests(TestCase):
    def test_all_daily_money_fields_round_trip_cents(self):
        user=User.objects.create_user(username='decimal-daily')
        token=UserWBToken.objects.create(user=user,wb_api_token='demo-wb-token-cents')
        money=dict(total_sum_orders=D('1000.19'),adv_expenses=D('12.34'),orders_sum_PK=D('123.45'),
                   cost_AYK=D('10.01'),cost_APK=D('2.33'))
        row=Statics.objects.create(user=user,token=token,article_number_WB='101',date=date(2026,12,1),**money)
        row.refresh_from_db()
        for field,value in money.items(): self.assertEqual(getattr(row,field),value)
