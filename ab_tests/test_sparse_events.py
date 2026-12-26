from math import comb
from django.test import SimpleTestCase
from .statistical_comparison import compare_proportions


class SparseEventComparisonTests(SimpleTestCase):
    def test_four_events_are_not_evidence_at_five_percent(self):
        # Conditional 2x2 enumeration, independently using exact integers.
        expected = 2 * comb(10000, 4) / comb(20000, 4)
        result = compare_proportions(0, 10000, 4, 10000)
        self.assertAlmostEqual(result["p_value"], expected, places=8)
        self.assertGreater(result["p_value"], .05)
        self.assertEqual(result["test_method"], "fisher_two_sided")

    def test_swapping_variants_preserves_two_sided_result(self):
        self.assertAlmostEqual(compare_proportions(0, 10000, 4, 10000)["p_value"],
                               compare_proportions(4, 10000, 0, 10000)["p_value"], places=9)

    def test_identical_and_invalid_counts(self):
        self.assertEqual(compare_proportions(0, 10000, 0, 10000)["p_value"], 1)
        for values in ((1, 0, 1, 10), (11, 10, 0, 10), (-1, 10, 1, 10), (1.5, 10, 1, 10)):
            self.assertIsNone(compare_proportions(*values)["p_value"])

    def test_pathological_sparse_table_refuses_unbounded_work(self):
        result = compare_proportions(2, 20000000, 399998, 2000000000000)
        self.assertIsNone(result["p_value"])
        self.assertEqual(result["reason"], "sparse_table_limit")
