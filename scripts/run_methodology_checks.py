"""Run the passport's reproducible synthetic cases with machine-readable outcomes.

No production settings, service credentials or databases are used. Inputs and
independent expected values live in the named test methods and reference docs.
"""
import json
from pathlib import Path
import sys
from unittest import TextTestResult

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import scripts.run_local_checks
import django
django.setup()
from django.test.runner import DiscoverRunner

outcomes = []


class EvidenceResult(TextTestResult):
    def addSuccess(self, test):
        super().addSuccess(test)
        outcomes.append({"test": test.id(), "status": "passed"})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        outcomes.append({"test": test.id(), "status": "failed"})

    def addError(self, test, err):
        super().addError(test, err)
        outcomes.append({"test": test.id(), "status": "error"})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        outcomes.append({"test": test.id(), "status": "skipped", "reason": reason})


class EvidenceRunner(DiscoverRunner):
    def get_resultclass(self):
        return EvidenceResult


labels = [
    "price_tools.test_methodology", "price_tools.tests.RepricerPriceSourceTests",
    "promotion_tools.test_methodology", "promotion_tools.tests",
    "ab_tests.test_sparse_events", "ab_tests.test_comparison", "ab_tests.tests",
    "leftovers.test_methodology", "leftovers.test_planning", "leftovers.test_procurement",
    "unit_economics.test_methodology", "unit_economics.test_financial_reports",
    "unit_economics.test_commercial_workflows", "unit_economics.test_strategies",
    "unit_economics.test_stock_demand_guards", "search_tools.tests", "search_tools.test_methodology",
    "product_cards.test_update_safety", "feedback_tools.test_reply_safety",
    "statistics_app.test_methodology", "statistics_app.test_money_sources",
    "workspaces.test_signal_methodology", "payments.tests.SubscriptionLifecycleTests",
]
failures = EvidenceRunner(verbosity=1, interactive=False).run_tests(labels)
output = ROOT / "docs/tool-methodology/evidence/methodology-test-results.json"
output.write_text(json.dumps({"scope": "isolated synthetic SQLite; no live WB or payments",
                              "failures": failures, "tests": outcomes}, indent=2) + "\n", encoding="utf-8")
print(f"Evidence: {output}; tests={len(outcomes)}; failures={failures}")
sys.exit(bool(failures))
