"""Independent, synthetic methodology examples; no DB, WB or paid services.

Run with the project's test dependencies: python scripts/run_tool_reference_cases.py
Expected values below are hand-derived constants, not calls to GlaDO functions.
"""
import argparse
from datetime import date
from decimal import Decimal as D
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import scripts.run_local_checks  # isolated settings, no service credentials
import django
django.setup()

from ab_tests.services import two_proportion_p_value
from leftovers.planning import build_purchase_plan
from leftovers.views import calculate_turnover_by_cluster
from price_tools.services import decide_reprice
from product_cards.services import update_product_card
from promotion_tools.services import calculate_bid
from search_tools.services import find_article_rank
from statistics_app.views import calculate_detailed_metrics
from unit_economics.calculations import calculate_economics


def examples():
    # Define the oracle before executing the application. Equal-sized samples
    # with four total events have two-sided Fisher p ≈ 2 * (1/2)^4 = .125;
    # sampling without replacement changes the fourth decimal, not the decision.
    expectations = {
        "ab_sparse_events": {"expected": "p >= .05", "basis": "0/10000 vs 4/10000; exact conditional p about .125"},
        "bid_incompatible_bounds": {"expected": False, "basis": "official minimum 180 RUB exceeds seller maximum 120 RUB; refuse"},
        "purchase_budget": {"expected": [84, 840, 36], "basis": "14*10-20=120 units; budget 900 / cost10 / pack12 -> 7 packs"},
        "turnover_no_orders": {"expected": None, "basis": "10 / (0/14) is undefined, not zero days"},
        "unit_profit": {"expected": "40", "basis": "1000-2*300-60 tax-100 commission-2*50 WB-100 ads=40"},
        "seo_invalid_schema": {"expected": "error", "basis": "missing products array cannot establish not-found"},
        "card_partial_update": {"expected": "preserved_or_refused", "basis": "title-only input must not submit blank brand/sizes"},
        "funnel_placement_revenue": {"expected": None, "basis": "seller total 1000 cannot be attributed separately to each placement"},
        "repricer_exact_constraints": {"expected": True, "basis": "seller 1000, costs500, tax6+commission14, profit>=100, upper1100; submitted integer base must satisfy all"},
    }
    actual = {}
    p = two_proportion_p_value(0, 10000, 4, 10000)
    actual["ab_sparse_events"] = {"actual": p, "passed": p is None or p >= .05}
    rule = NS(min_bid=D(50), max_bid=D(120), bid_step=D(10), min_views=100,
              min_clicks=10, min_spend=D(100), strategy="target_cpo", target_cpo=D(100), placement="search")
    bid = calculate_bid({"views":1000,"clicks":100,"orders":1,"cost":500},rule,current_bid=D(100),official_min_bid=D(180))
    actual["bid_incompatible_bounds"] = {"actual":bid["actionable"],"new_bid":str(bid["new_bid"]),"passed":bid["actionable"] is False}
    plan = build_purchase_plan([{"article":"123456","stock":20,"daily_demand":10,"purchase_cost":10,
        "lead_time_days":7,"review_days":7,"safety_days":0,"pack_size":12,"minimum_order":24}],budget=900,as_of=date(2026,12,15))
    line=plan['rows'][0]; values=[line['quantity'],int(line['amount']),line['unfunded_quantity']]
    actual['purchase_budget']={'actual':values,'passed':values==expectations['purchase_budget']['expected']}
    with patch('leftovers.views.distribute_stocks_to_regions',return_value={'Central':10}):
        turnover=calculate_turnover_by_cluster({}, {'regions':{'Central':0}}, ['Central'])['Central']['turnover']
    actual['turnover_no_orders']={'actual':turnover,'passed':turnover is None}
    cost=NS(direct_unit_cost=D(300),wb_unit_cost=D(50),tax_rate=D(6),wb_commission_rate=D(10),
            logistics_cost=D(30),storage_cost=D(10),penalty_cost=D(0),paid_acceptance_cost=D(10))
    profit=calculate_economics(revenue=1500,orders=3,buyouts_sum=1000,buyouts_num=2,ad_cost=100,cost=cost)['profit']
    actual['unit_profit']={'actual':str(profit),'passed':profit==D(40)}
    with patch('search_tools.services._search_page',return_value={}):
        try:
            find_article_rank('synthetic','123456',max_pages=1)
            result='not_found'
        except ValueError:
            result='error'
    actual['seo_invalid_schema']={'actual':result,'passed':result=='error'}
    card={'nmID':123456,'vendorCode':'fixture','title':'original','brand':'keep-brand','sizes':[{'chrtID':1}]}
    with patch('product_cards.services.is_demo_token',return_value=False), patch('product_cards.services.fetch_product_card',return_value=card), patch('product_cards.services._post_wb_json',return_value={}) as send:
        try:
            update_product_card(NS(user=NS(),wb_api_token='synthetic-inert-test'),{'nmID':123456,'title':'new-title'})
            payload=send.call_args.args[2][0]
            kept=payload.get('brand')=='keep-brand' and payload.get('sizes')==card['sizes']
            result='preserved' if kept else 'fields_erased'
        except Exception as exc:
            result='refused' if type(exc).__name__=='ProductCardAPIError' else type(exc).__name__
    actual['card_partial_update']={'actual':result,'passed':result in ('preserved','refused')}
    stat=NS(views_AYK=100,clicks_AYK=10,basket_AYK=5,orders_AYK=2,cost_AYK=100,total_sum_orders=1000)
    metrics=calculate_detailed_metrics(stat,'search')
    actual['funnel_placement_revenue']={'actual':metrics['ad_orders_sum'],'passed':metrics['ad_orders_sum'] is None}
    rule=NS(strategy='target_margin',min_price=D(700),max_price=D(1100),max_change_percent=D(10),
        target_margin=D(20),minimum_profit=D(100),price_step=D(1),keep_discount=False,include_ad_cost=False)
    decision=decide_reprice({'article':'123456','seller_price_verified':True,'seller_discounted_price':1000,
        'seller_base_price':1000,'seller_discount':0},rule,{'123456':{'direct_cost':D(500),'tax_rate':6,'commission_rate':14}})
    submitted=decision['new_base_price']*(1-decision['discount']/100)
    passed= D(900)<=submitted<=D(1100) and submitted*D('.8')-D(500)>=D(100)
    actual['repricer_exact_constraints']={'actual':passed,'submitted_price':str(submitted),'passed':passed}
    return [{'id':key,**oracle,**actual[key]} for key,oracle in expectations.items()]


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    rows=examples()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({'scope':'synthetic, no external calls','cases':rows},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'cases':len(rows),'passed':sum(row['passed'] for row in rows),'output':str(args.output)}))
