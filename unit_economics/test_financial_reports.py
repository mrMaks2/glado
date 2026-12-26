from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from api_tokens.models import UserWBToken
from .models import FinancialOperation, FinancialReportImport


class FinancialReportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="finance-owner",
            email="finance@example.test",
            password="test-password",
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Finance",
            wb_api_token="demo-wb-token-finance",
            articul_numbers=["101"],
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def row(self, **changes):
        return {
            "rrdId": 1,
            "rrDate": "2026-10-01",
            "nmId": 101,
            "docTypeName": "Продажа",
            "sellerOperName": "Продажа",
            "forPay": "100.25",
            "retailAmount": "125.50",
            **changes,
        }

    def upload(self, rows):
        return self.client.post(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {"token_id": self.token.id, "rows": rows},
            format="json",
        )

    def test_repeat_and_overlap_do_not_double_count_and_returns_are_signed(self):
        self.assertEqual(self.upload([self.row()]).status_code, 200)
        self.assertEqual(self.upload([self.row()]).json()["created"], 0)
        self.assertEqual(
            self.upload([self.row(), self.row(rrdId=2, docTypeName="Возврат")]).json()[
                "created"
            ],
            1,
        )
        report = self.client.get(
            "/api/frontend/tools/unit-economics/financial-reports/",
            {
                "token_id": self.token.id,
                "date_from": "2026-10-01",
                "date_to": "2026-10-01",
            },
        ).json()
        self.assertEqual(report["summary"]["totals"]["sale_payout"], 0)
        self.assertEqual(FinancialOperation.objects.count(), 2)
        self.assertIsNone(report["summary"]["totals"]["storage"])
        self.assertIsNone(report["summary"]["profit"])
        self.assertEqual(report["operations"][0]["raw"]["forPay"], "100.25")

    def test_conflicting_source_row_is_rejected_without_partial_import(self):
        self.upload([self.row()])
        response = self.upload([self.row(rrdId=2), self.row(forPay="1000")])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(FinancialOperation.objects.count(), 1)
        self.assertEqual(FinancialReportImport.objects.count(), 1)

    def test_unallocated_costs_are_visible(self):
        self.upload([self.row(nmId=0, storageFee="12.50")])
        self.assertEqual(FinancialOperation.objects.get().article_number, "")
