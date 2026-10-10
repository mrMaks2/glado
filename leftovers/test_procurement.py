from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot, ProductVariant
from catalog.services import sync_token_catalog
from unit_economics.models import ProductCost, ProductStrategy
from unit_economics.strategies import CommercialGuard
from .models import PurchaseOrder, Supplier
from .procurement import build_scenarios


class ProcurementTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="buyer", email="buyer@example.test"
        )
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Purchases",
            wb_api_token="demo-wb-token-purchase",
            articul_numbers=["101"],
        )
        self.today = timezone.localdate()
        cabinet = sync_token_catalog(self.token)
        self.product = cabinet.cabinet_products.get(product__external_id="101")
        ProductVariant.objects.create(
            cabinet_product=self.product, external_id="size1", size="M"
        )
        self.supplier = Supplier.objects.create(
            token=self.token, name="Factory", lead_time_days=4, pack_size=5
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = "/api/frontend/leftovers/procurement/"

    def order(self, **changes):
        return {
            "action": "order",
            "token_id": self.token.id,
            "supplier_id": self.supplier.id,
            "reference": "PO-1",
            "status": "placed",
            "ordered_on": str(self.today),
            "expected_on": str(self.today + timedelta(days=4)),
            "lines": [
                {
                    "article": "101",
                    "variant": "size1",
                    "quantity": 100,
                    "purchase_cost": "10",
                    "pack_size": 5,
                }
            ],
            "payments": [{"date": str(self.today), "amount": "1000", "paid": True}],
            **changes,
        }

    def products(self, **changes):
        return [
            {
                "article": "101",
                "variant": "size1",
                "stock": 10,
                "daily_demand": 5,
                "purchase_cost": 10,
                "supplier_id": self.supplier.id,
                "review_days": 10,
                "safety_days": 0,
                **changes,
            }
        ]

    def test_persistent_incoming_does_not_duplicate_order_and_preserves_versions(self):
        response = self.client.post(self.url, self.order(), format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            self.client.post(self.url, self.order(), format="json").status_code, 400
        )
        first = build_scenarios(self.token, {"products": self.products()})["base"]
        self.assertEqual(first["rows"][0]["quantity"], 0)
        order = response.json()["order"]
        updated = self.client.post(
            self.url,
            self.order(
                id=order["id"],
                revision=order["revision"],
                expected_on=str(self.today + timedelta(days=30)),
            ),
            format="json",
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(PurchaseOrder.objects.get().history.count(), 2)
        second = build_scenarios(self.token, {"products": self.products()})["base"]
        self.assertGreater(second["rows"][0]["quantity"], 0)
        self.assertEqual(
            self.client.post(
                self.url, self.order(id=order["id"], revision=1), format="json"
            ).status_code,
            400,
        )

    def test_late_receipts_do_not_fund_early_payments(self):
        inputs = {
            "products": self.products(payment_date=str(self.today)),
            "cash": {
                "opening_balance": "20",
                "receipts": [
                    {"date": str(self.today + timedelta(days=2)), "amount": "1000"}
                ],
            },
        }
        result = build_scenarios(self.token, inputs)
        self.assertEqual(set(result), {"weak", "base", "strong"})
        self.assertEqual(result["base"]["rows"][0]["quantity"], 0)
        inputs["products"][0]["payment_date"] = str(self.today + timedelta(days=2))
        self.assertGreater(
            build_scenarios(self.token, inputs)["base"]["rows"][0]["quantity"], 0
        )

    def test_existing_unpaid_obligations_reduce_cash_available(self):
        self.client.post(
            self.url,
            self.order(
                payments=[
                    {
                        "date": str(self.today + timedelta(days=1)),
                        "amount": "1000",
                        "paid": False,
                    }
                ],
                expected_on=str(self.today + timedelta(days=30)),
            ),
            format="json",
        )
        result = build_scenarios(
            self.token,
            {"products": self.products(), "cash": {"opening_balance": "1050"}},
        )["base"]
        self.assertEqual(result["rows"][0]["quantity"], 5)
        self.assertFalse(result["cash_gap"])
        self.assertEqual(result["cash_calendar"][-1]["balance"], Decimal(0))

    def test_eta_change_immediately_changes_price_and_ad_constraints(self):
        self.client.post(self.url, self.order(), format="json")
        ProductCost.objects.create(
            user=self.user,
            token=self.token,
            article_number="101",
            cost_price=1,
            tax_rate=0,
        )
        ProductStrategy.objects.create(
            token=self.token,
            article_number="101",
            minimum_profit=0,
            daily_demand=5,
            next_supply_date=self.today + timedelta(days=1),
            safety_days=0,
        )
        ProductSnapshot.objects.create(
            cabinet_product=self.product, captured_at=timezone.now(), stock=30
        )
        decision = {
            "article_id": "101",
            "old_price": Decimal(100),
            "new_price": Decimal(90),
            "old_base_price": Decimal(100),
            "new_base_price": Decimal(90),
            "old_discount": 0,
            "discount": 0,
            "status": "preview",
            "metrics": {},
        }
        self.assertEqual(
            CommercialGuard(self.token).apply([dict(decision)], "repricer")[0][
                "status"
            ],
            "preview",
        )
        order = PurchaseOrder.objects.get()
        self.client.post(
            self.url,
            self.order(
                id=order.id,
                revision=1,
                expected_on=str(self.today + timedelta(days=20)),
            ),
            format="json",
        )
        self.assertEqual(
            CommercialGuard(self.token).apply([dict(decision)], "repricer")[0][
                "status"
            ],
            "skipped",
        )

    def test_draft_versions_and_variant_validation(self):
        body = {
            "token_id": self.token.id,
            "action": "draft",
            "name": "Weekly",
            "products": self.products(),
        }
        first = self.client.post(self.url, body, format="json")
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(
            self.client.post(self.url, body, format="json").status_code, 400
        )
        second = self.client.post(self.url, {**body, "revision": 1}, format="json")
        self.assertEqual(second.json()["draft"]["revision"], 2)
        self.assertEqual(
            self.client.post(
                self.url,
                {**body, "revision": 2, "products": self.products(variant="foreign")},
                format="json",
            ).status_code,
            400,
        )

    def test_receipt_history_measures_actual_supplier_lead(self):
        self.client.post(
            self.url,
            self.order(
                status="received",
                ordered_on=str(self.today - timedelta(days=7)),
                received_on=str(self.today),
            ),
            format="json",
        )
        result = self.client.get(self.url, {"token_id": self.token.id}).json()
        self.assertEqual(result["suppliers"][0]["observed_lead"]["median"], 7)
        invalid = self.order(
            reference="PO-2",
            lines=[{"article": "101", "quantity": 3, "purchase_cost": "10"}],
        )
        self.assertEqual(
            self.client.post(self.url, invalid, format="json").status_code, 400
        )

    def test_aggregate_plan_includes_variant_orders_and_rejects_mixed_scope(self):
        self.client.post(self.url, self.order(), format="json")
        plan = build_scenarios(self.token, {"products": self.products(variant="")})[
            "base"
        ]
        self.assertEqual(plan["rows"][0]["incoming_in_horizon"], 100)
        self.assertEqual(plan["rows"][0]["quantity"], 0)
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            build_scenarios(
                self.token, {"products": self.products() + self.products(variant="")}
            )
