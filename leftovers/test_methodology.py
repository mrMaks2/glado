from datetime import date
from unittest.mock import patch
from django.test import SimpleTestCase
from .planning import build_purchase_plan
from .views import calculate_turnover_by_cluster


class InventoryMethodologyTests(SimpleTestCase):
    def test_zero_observed_orders_is_not_zero_days_cover(self):
        with patch('leftovers.views.distribute_stocks_to_regions',return_value={'Central':20}):
            result=calculate_turnover_by_cluster({},{'regions':{'Central':0}},['Central'])
        self.assertIsNone(result['Central']['turnover'])

    def test_observed_calendar_cover_is_explicit_arithmetic(self):
        with patch('leftovers.views.distribute_stocks_to_regions',return_value={'Central':20}):
            result=calculate_turnover_by_cluster({},{'regions':{'Central':14}},['Central'])
        self.assertEqual(result['Central']['turnover'],20)

    def test_budget_allocation_is_deterministic_under_input_permutation(self):
        items=[{'article':sku,'stock':0,'daily_demand':5,'purchase_cost':10,'lead_time_days':1,
                'review_days':1,'safety_days':0} for sku in ('101','102')]
        for rows in (items,list(reversed(items))):
            plan=build_purchase_plan(rows,budget=150,as_of=date(2026,12,15))
            self.assertEqual([(row['article'],row['quantity']) for row in plan['rows']],[('101',10),('102',5)])
            self.assertEqual(plan['total_cost'],150)

    def test_demand_scaling_without_fixed_stock_or_rounding_scales_quantity(self):
        item={'article':'101','stock':0,'daily_demand':5,'purchase_cost':10,'lead_time_days':1,'review_days':1,'safety_days':0}
        first=build_purchase_plan([item],as_of=date(2026,12,15))
        second=build_purchase_plan([{**item,'daily_demand':10}],as_of=date(2026,12,15))
        self.assertEqual((first['rows'][0]['quantity'],second['rows'][0]['quantity']),(10,20))
