"""Reproduce the daily SKU money regression using fixed, synthetic observations."""
import json
from decimal import Decimal
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import scripts.run_local_checks  # isolated settings, no real environment
import django
django.setup()
from statistics_app.daily_statistics import daily_article_statistics
from statistics_app.models import Statics

evidence = ROOT / "docs/tool-methodology/evidence"
before = json.loads((evidence / "money-source-before.json").read_text(encoding="utf-8"))
# The oracle is the explicit per-SKU amount 12.34 in the source, not a
# distribution of the campaign's unrelated cash transaction of 1000.
expected = Decimal("12.34")
result = daily_article_statistics(before["input"], {1: {}}, {}, [], 101, "2026-12-01",
                                  {(1, "2026-12-01"): before["campaign_cash_spend"]})
prepared = Statics._meta.get_field("adv_expenses").get_prep_value(expected)
output = {**before, "actual_sku_spend": str(result["adv_expenses"]),
          "actual_field_prep": str(prepared), "ad_spend_source": result["ad_spend_source"],
          "passed": result["adv_expenses"] == expected and prepared == expected,
          "database_round_trip": "statistics_app.test_money_sources.StoredMoneyPrecisionTests"}
(evidence / "money-source-after.json").write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"passed": output["passed"], "actual": output["actual_sku_spend"]}))
