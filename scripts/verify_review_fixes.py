"""Reproduce the attached review examples using the current implementation.

Usage: python scripts/verify_review_fixes.py [output.json]
No database reads, WB calls, messages or production configuration are used.
"""

# ruff: noqa: E402 -- Django must be configured before importing model-backed services.
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import run_local_checks  # noqa: F401 -- installs isolated test configuration
import django

django.setup()

from price_tools.services import build_price_upload_payload, decide_reprice
from statistics_app.tasks import calculate_buyouts_from_sales
from unit_economics.calculations import calculate_economics
from workspaces.api import _summary


rule = SimpleNamespace(
    strategy="target_margin",
    min_price=Decimal("600"),
    max_price=Decimal("650"),
    max_change_percent=Decimal("10"),
    target_margin=Decimal("20"),
    minimum_profit=Decimal("100"),
    keep_discount=False,
    include_ad_cost=False,
    price_step=Decimal("10"),
)
row = {
    "article": "101",
    "price": "700",
    "seller_discounted_price": "700",
    "seller_base_price": "700",
    "seller_discount": "0",
    "seller_price_verified": True,
}
costs = {
    "101": {
        "direct_cost": Decimal("500"),
        "wb_cost": Decimal("50"),
        "tax_rate": Decimal("6"),
        "commission_rate": Decimal("20"),
    }
}
decision = decide_reprice(row, rule, costs)
cost = SimpleNamespace(
    direct_unit_cost=Decimal("500"),
    wb_unit_cost=Decimal("50"),
    tax_rate=Decimal("6"),
    wb_commission_rate=Decimal("20"),
    logistics_cost=Decimal("50"),
    storage_cost=Decimal("0"),
    penalty_cost=Decimal("0"),
    paid_acceptance_cost=Decimal("0"),
)
stat = SimpleNamespace(
    token_id=1,
    article_number_WB="101",
    date=date(2026, 10, 1),
    total_sum_orders=Decimal("10000"),
    total_num_orders=10,
    buyouts_num=10,
    buyouts_sum=Decimal("10000"),
    adv_expenses=Decimal("1000"),
)
dashboard = _summary([stat], SimpleNamespace(get=lambda *_args: cost))
unit = calculate_economics(
    revenue=10000, orders=10, buyouts_num=10, buyouts_sum=10000, ad_cost=1000, cost=cost
)
sales = calculate_buyouts_from_sales(
    [{"date": "2026-10-01T12:00:00", "nmId": 101, "isRealization": True}]
)
sale = sales[("2026-10-01", "101")]
assert decision["status"] == "skipped"
assert build_price_upload_payload([decision]) == {"data": []}
assert dashboard["profit"] == unit["profit"] == Decimal("900")
assert sale["sum"] is None and sale["missing_price_count"] == 1
result = {
    "scope": "Synthetic examples; current imported functions; no database, WB requests or production actions.",
    "repricer": {
        "status": decision["status"],
        "reason": decision["decision"],
        "prices_sent": 0,
    },
    "shared_profit": {
        "dashboard": dashboard["profit"],
        "unit_economics": unit["profit"],
        "difference": dashboard["profit"] - unit["profit"],
        "basis": "buyouts",
    },
    "missing_sale_price": sale,
}
serialized = json.dumps(result, ensure_ascii=False, indent=2, default=str)
if len(sys.argv) > 1:
    Path(sys.argv[1]).write_text(serialized + "\n", encoding="utf-8")
print(serialized)
