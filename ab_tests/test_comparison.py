from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from .models import ABTest
from .services import build_test_comparison, state_switching, two_proportion_p_value


class ComparisonValidityTests(SimpleTestCase):
    def test_model(
        self,
        *,
        status=ABTest.STATUS_RUNNING,
        exposures=(1000, 1000, 1000),
        successes=(100, 10, 12),
    ):
        variants = [
            SimpleNamespace(
                id=i,
                name=str(i),
                total_views=1000,
                total_clicks=100,
                total_atbs=atbs,
                total_orders=0,
                total_cost=Decimal("10"),
                total_exposure_seconds=exposure,
                status="active",
                source_url=f"https://example.com/{i}.jpg",
                source_file=None,
                original_filename="",
                file_size=0,
                published_url="",
                position=i,
            )
            for i, (exposure, atbs) in enumerate(zip(exposures, successes), 1)
        ]
        intervals = MagicMock()
        intervals.filter.return_value.values.return_value.annotate.return_value = [
            {"variant_id": variant.id, "intervals_count": 3, "cycles_count": 3}
            for variant in variants
        ]
        manager = MagicMock()
        manager.all.return_value = variants
        return SimpleNamespace(
            settings={"minimum_cycles": 3},
            intervals=intervals,
            variants=manager,
            status=status,
        )

    def test_running_test_does_not_declare_a_winner(self):
        result = build_test_comparison(self.test_model())
        self.assertEqual(result["winner_status"], "preliminary")
        self.assertIsNone(result["winner"])

    def test_final_result_compares_all_pairs_with_correction(self):
        result = build_test_comparison(self.test_model(status=ABTest.STATUS_COMPLETED))
        self.assertEqual(len(result["comparisons"]), 3)
        self.assertEqual(result["correction"], "holm_all_pairs")
        self.assertEqual(result["winner"]["id"], 1)
        self.assertFalse(result["causal_effect_proven"])
        self.assertTrue(
            all(
                pair["adjusted_p_value"] >= pair["p_value"]
                for pair in result["comparisons"]
            )
        )

    def test_unequal_exposure_blocks_result(self):
        result = build_test_comparison(
            self.test_model(status=ABTest.STATUS_COMPLETED, exposures=(1000, 300, 1000))
        )
        self.assertEqual(result["winner_status"], "conditions_unbalanced")
        self.assertIsNone(result["winner"])

    def test_non_binomial_counts_are_not_forced_into_a_p_value(self):
        self.assertIsNone(two_proportion_p_value(20, 10, 1, 10))

    def test_excluding_a_variant_does_not_create_a_statistical_winner(self):
        test = self.test_model(status=ABTest.STATUS_COMPLETED)
        test.variants.all.return_value[-1].status = "excluded"
        result = build_test_comparison(test)
        self.assertEqual(result["winner_status"], "conditions_changed")
        self.assertIsNone(result["winner"])

    @patch("ab_tests.services.complete_test")
    @patch("ab_tests.services.build_test_comparison", return_value={"winner": None})
    @patch("ab_tests.services.next_variant", return_value=(None, True))
    def test_planned_stop_does_not_publish_an_unproven_winner(
        self, _next, _comparison, complete
    ):
        test = SimpleNamespace(
            settings={"statistics_version": 2, "planned_cycles": 3},
            current_cycle=3,
            final_action="winner",
        )
        state_switching(test)
        complete.assert_called_once_with(test, final_action="manual")
