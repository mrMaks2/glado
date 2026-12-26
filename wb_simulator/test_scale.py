from datetime import date, timedelta
from unittest import TestCase

from . import scale
from .fixtures import initial_state
from .server import dispatch


class LargeStoreTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = date(2026, 12, 24)
        cls.state = scale.populate_state(initial_state(cls.today))
        cls.store = cls.state["cabinets"]["9001"]
        cls.products = cls.store["products"]
        cls.day = cls.today - timedelta(days=1)

    def test_inventory_and_catalogue_cursor(self):
        numbers = []
        cursor = {"limit": 100}
        for _ in range(15):
            status, data = dispatch(self.state, self.store, "POST", "/content/v2/get/cards/list", {},
                                    {"settings": {"cursor": cursor}}, {})
            self.assertEqual(status, 200)
            numbers.extend(p["nmID"] for p in data["cards"])
            cursor = dict(data["cursor"], limit=100)
        self.assertEqual(numbers, list(range(310000, 311500)))
        self.assertEqual(len({r["id"] for r in self.store["feedbacks"]}), 4500)
        for i, product in enumerate(self.products):
            depots = scale.distribution(product["stock"], i)
            self.assertEqual(sum(r["quantity"] for r in depots), product["stock"])
            self.assertEqual({r["warehouseName"] for r in depots}, set(scale.DEPOTS))

    def test_two_funnel_batches_match_orders_and_sales(self):
        day = self.day.isoformat()
        period = {"start": day, "end": day}
        total = 0
        for items in (self.products[:1000], self.products[1000:]):
            status, data = dispatch(self.state, self.store, "POST", "/api/analytics/v3/sales-funnel/products", {},
                                    {"selectedPeriod": period, "limit": len(items), "offset": 0,
                                     "nmIds": [p["nmID"] for p in items]}, {})
            self.assertEqual(status, 200)
            rows = data["data"]["products"]
            self.assertEqual(len(rows), len(items))
            total += sum(x["statistic"]["selected"]["orderCount"] for x in rows)
        orders = scale.events(self.products, [day], False)
        sales = scale.events(self.products, [day], True)
        self.assertEqual(total, len(orders))
        self.assertGreater(sum(o["isCancel"] for o in orders), 0)
        self.assertTrue(any(x["saleID"].startswith("R") for x in sales))
        sold = [x for x in sales if x["isRealization"] and x["saleID"].startswith("S")]
        self.assertEqual(len(sold), sum(scale.daily(p, self.day).sold for p in self.products))
        self.assertEqual(sum(x["finishedPrice"] for x in sales), sum(x["finishedPrice"] for x in sold))
        self.assertEqual(scale.events(self.products, [day], False, orders[80]["lastChangeDate"]), orders[81:])

    def test_advertising_and_price_history(self):
        reports = list(scale.campaign_report(self.products, self.store["adverts"], [self.day.isoformat()]))
        self.assertEqual(len(reports), 30)
        self.assertEqual(sum(a["sum"] for a in reports), sum(scale.daily(p, self.day).spend for p in self.products))
        history = [scale.daily(self.products[17], self.day - timedelta(days=n)) for n in range(365)]
        self.assertGreater(len({f.discount for f in history}), 1)
        self.assertGreater(len({f.price for f in history}), 1)
        self.assertGreater(sum(f.opens for f in history[:20]), sum(f.opens for f in history[120:140]))
