from django.test import SimpleTestCase

from common.wb_dom_parser import rows_from_snapshot


class NumericProductTitleTests(SimpleTestCase):
    def test_model_number_in_title_does_not_become_a_price(self):
        for snapshot in (
            {"article": "101", "productName": "Футболка GlaDO 101", "priceText": "900 ₽",
             "fullText": "Футболка GlaDO 101\n900 ₽ 1 000 ₽ -10%"},
            {"article": "101", "productName": "Футболка GlaDO 101", "priceText": "900 ₽",
             "priceBlockText": "900 ₽ 1 000 ₽ -10%",
             "fullText": "Футболка GlaDO 101\n900 ₽ 1 000 ₽ -10%"},
        ):
            with self.subTest(snapshot=snapshot):
                row = rows_from_snapshot({"cards": [snapshot]})["101"]
                self.assertEqual(row["price"], 1000)
                self.assertEqual(row["discounted_price"], 900)
                self.assertEqual(row["discount"], 10)
