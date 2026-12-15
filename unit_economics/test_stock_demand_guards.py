from datetime import timedelta
from decimal import Decimal
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import sync_token_catalog
from statistics_app.models import Statics
from .action_plans import validate_joint_actions
from .models import ProductCost, ProductStrategy
from .strategies import CommercialGuard


class StockDemandGuardTests(TestCase):
    def setUp(self):
        self.user=User.objects.create_user(username='stock-demand',is_staff=True)
        self.token=UserWBToken.objects.create(user=self.user,wb_api_token='demo-wb-token-demand',articul_numbers=['101'])
        cabinet=sync_token_catalog(self.token)
        self.product=cabinet.cabinet_products.get(product__external_id='101')
        ProductCost.objects.create(user=self.user,token=self.token,article_number='101',cost_price=10)
        self.policy=ProductStrategy.objects.create(token=self.token,article_number='101',minimum_profit=0,daily_demand=None,safety_days=1)
        for day in range(1,15):
            Statics.objects.create(user=self.user,token=self.token,article_number_WB='101',date=timezone.localdate()-timedelta(days=day),
                total_num_orders=1,buyouts_num=1,buyouts_sum=100,adv_expenses=0)
        ProductSnapshot.objects.create(cabinet_product=self.product,stock=100,captured_at=timezone.now())

    def price(self):
        return {'article_id':'101','old_price':Decimal(100),'new_price':Decimal(90),'old_base_price':Decimal(100),
                'new_base_price':Decimal(90),'discount':Decimal(0),'status':'preview','metrics':{}}

    def test_calendar_orders_do_not_establish_uncensored_demand(self):
        guard=CommercialGuard(self.token)
        self.assertIsNone(guard.contexts['101']['daily_demand'])
        self.assertEqual(guard.contexts['101']['calendar_order_rate'],1)
        decision=guard.apply([self.price()],'repricer')[0]
        self.assertEqual(decision['status'],'skipped')

    def test_manual_demand_can_enable_a_feasible_guarded_action(self):
        self.policy.daily_demand=1; self.policy.save(update_fields=['daily_demand'])
        decision=CommercialGuard(self.token).apply([self.price()],'repricer')[0]
        self.assertEqual(decision['status'],'preview')

    def test_zero_stock_blocks_growth_even_without_a_next_delivery_date(self):
        self.policy.daily_demand=1; self.policy.save(update_fields=['daily_demand'])
        ProductSnapshot.objects.create(cabinet_product=self.product,stock=0,captured_at=timezone.now())
        self.assertEqual(CommercialGuard(self.token).apply([self.price()],'repricer')[0]['status'],'skipped')

    def test_joint_plan_rejects_growth_on_zero_stock_without_an_optional_policy(self):
        self.policy.delete()
        ProductSnapshot.objects.create(cabinet_product=self.product,stock=0,captured_at=timezone.now())
        with self.assertRaises(ValidationError):
            validate_joint_actions(self.token,'101',[{'kind':'repricer','prepared':{'decisions':[self.price()]}}])

    def test_unverified_legacy_spend_cannot_fund_automatic_bid_growth(self):
        self.policy.daily_demand=1; self.policy.save(update_fields=['daily_demand'])
        def bid(): return {'article_id':'101','old_bid':100,'new_bid':110,'actionable':True,'metrics':{}}
        self.assertFalse(CommercialGuard(self.token).apply([bid()],'autobidder')[0]['actionable'])
        Statics.objects.filter(token=self.token).update(ad_spend_source='wb_campaign_sku')
        self.assertTrue(CommercialGuard(self.token).apply([bid()],'autobidder')[0]['actionable'])
