from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.contrib.auth import get_user_model
from django.core.cache import cache
from datetime import date, timedelta

from api_tokens.models import UserWBToken
from .models import Statics
from .views import prepare_statistics_data

from .tasks import calculate_buyouts_from_sales


class SaleAmountQualityTests(SimpleTestCase):
    def sale(self, **values):
        return {
            "date": "2026-10-01T12:00:00",
            "nmId": 101,
            "isRealization": True,
            **values,
        }

    def test_missing_or_invalid_price_keeps_count_and_marks_amount_unknown(self):
        for value in (None, "", "invalid", "NaN", "Infinity", -1):
            with self.subTest(value=value):
                result = calculate_buyouts_from_sales([self.sale(priceWithDisc=value)])[
                    ("2026-10-01", "101")
                ]
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["missing_price_count"], 1)
                self.assertIsNone(result["sum"])

    def test_incomplete_bucket_cannot_become_a_complete_partial_total(self):
        result = calculate_buyouts_from_sales(
            [self.sale(), self.sale(priceWithDisc="123.45")]
        )[("2026-10-01", "101")]
        self.assertEqual(result["count"], 2)
        self.assertIsNone(result["sum"])

    def test_cents_and_real_zero_are_preserved(self):
        result = calculate_buyouts_from_sales(
            [self.sale(priceWithDisc="123.45"), self.sale(priceWithDisc=0)]
        )[("2026-10-01", "101")]
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["sum"], Decimal("123.45"))

    def test_return_is_not_counted_as_a_buyout(self):
        self.assertEqual(
            calculate_buyouts_from_sales(
                [self.sale(saleID="R123", priceWithDisc=-100)]
            ),
            {},
        )


class StatisticsIncompleteAmountTests(TestCase):
    def test_daily_and_aggregate_amounts_stay_unknown_in_funnel(self):
        cache.clear()
        user = get_user_model().objects.create_user(username="funnel-amount")
        token = UserWBToken.objects.create(
            user=user, token_name="Funnel", wb_api_token="demo-wb-token-funnel"
        )
        first = date(2026, 10, 1)
        for day, amount, missing in (
            (first, Decimal("100.25"), 0),
            (first + timedelta(days=1), None, 1),
        ):
            Statics.objects.create(
                user=user,
                token=token,
                date=day,
                article_number_WB="101",
                buyouts_num=1,
                buyouts_sum=amount,
                buyouts_missing_price_count=missing,
            )
        result = prepare_statistics_data(
            Statics.objects.filter(token=token), first, first + timedelta(days=1)
        )
        self.assertIsNone(result["totals"]["all"]["buyouts_sum"])
        self.assertIsNone(result["totals"]["all"]["drr_buyouts"])
        self.assertIsNone(
            result["articles_data"]["101"]["totals"]["all"]["buyouts_sum"]
        )
