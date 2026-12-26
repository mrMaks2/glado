from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import patch
from django.test import SimpleTestCase
from .services import AutobidderSafetyError, build_bid_payload, calculate_bid, prepare_autobidder_run


class BidMethodologyTests(SimpleTestCase):
    def rule(self):
        return NS(min_bid=D(50),max_bid=D(120),bid_step=D(10),min_views=100,min_clicks=10,
            min_spend=D(100),strategy="target_cpo",target_cpo=D(100),placement="search",
            campaign_ids=["1"],article_ids=["101"],attribution_days=7,last_applied_at=None,
            last_snapshot_key="",cooldown_minutes=60,use_wb_recommendations=False,token=NS())

    def test_official_minimum_never_overrides_user_maximum(self):
        result=calculate_bid({"views":1000,"clicks":100,"orders":1,"cost":500},self.rule(),current_bid=100,official_min_bid=180)
        self.assertFalse(result["actionable"])
        self.assertEqual(result["new_bid"],D(100))

    def test_final_payload_refuses_outside_user_bounds(self):
        with self.assertRaises(AutobidderSafetyError):
            build_bid_payload(self.rule(),[{"campaign_id":"1","article_id":"101","new_bid":180}])

    def test_rubles_are_encoded_as_kopecks(self):
        result=build_bid_payload(self.rule(),[{"campaign_id":"1","article_id":"101","new_bid":D('100.37')}])
        self.assertEqual(result['bids'][0]['nm_bids'][0]['bid_kopecks'],10037)

    def test_zero_orders_do_not_report_free_acquisition(self):
        result=calculate_bid({"views":1000,"clicks":100,"orders":0,"cost":500},self.rule(),current_bid=100)
        self.assertIsNone(result['metrics']['cpo'])
        self.assertEqual(result['new_bid'],D(90))

    def test_no_observations_cannot_increase_bid_even_with_zero_threshold(self):
        rule=self.rule(); rule.min_views=0
        self.assertFalse(calculate_bid({},rule,current_bid=100)['actionable'])

    def test_prepare_blocks_missing_or_incompatible_official_floor(self):
        for floors in ({},{('1','101'):D(180)}):
            with self.subTest(floors=floors), patch('promotion_tools.services.validate_autobidder_rule'), \
                    patch('promotion_tools.services.check_daily_budget',return_value={'limit_reached':False}), \
                    patch('promotion_tools.services.fetch_campaign_states',return_value={'1':{'bids':{'101':100},'status':9,'payment_type':'cpm'}}), \
                    patch('promotion_tools.services.fetch_campaign_article_metrics',return_value=(date(2026,12,1),date(2026,12,7),{('1','101'):{'views':1000,'clicks':100,'orders':1,'cost':500}},'fixture')), \
                    patch('promotion_tools.services.fetch_minimum_bids',return_value=floors), \
                    patch('promotion_tools.services.is_demo_token',return_value=False):
                result=prepare_autobidder_run(self.rule())
                self.assertFalse(result['decisions'][0]['actionable'])
                self.assertEqual(result['decisions'][0]['new_bid'],D(100))
