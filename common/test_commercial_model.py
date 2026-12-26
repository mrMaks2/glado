import json
from decimal import Decimal
from pathlib import Path
from django.test import SimpleTestCase
from scripts.commercial_model import scenario


class SoloOwnerEconomicsTests(SimpleTestCase):
    def setUp(self):
        self.inputs=json.loads((Path(__file__).resolve().parents[1]/'docs/commercial/model-inputs.json').read_text(encoding='utf-8'))

    def test_zero_customers_still_requires_business_and_ip_insurance_funding(self):
        row=scenario(self.inputs, 0, 'maximum', 'base')
        self.assertEqual(row['insurance_reserve'], Decimal('4782.5'))
        self.assertEqual(row['owner_available_income'], 0)
        self.assertGreater(row['business_deficit'], 18000)

    def test_usn_is_reduced_by_contributions_without_double_counting(self):
        row=scenario(self.inputs, 1000, 'maximum', 'base')
        self.assertEqual(row['revenue'], Decimal('1542300'))
        self.assertEqual(row['usn_and_insurance'], Decimal('92538'))
        self.assertEqual(row['owner_available_income'], row['cash_result'])

    def test_vat_inclusive_price_is_divided_by_one_plus_rate(self):
        row=scenario(self.inputs, 1000, 'maximum', 'base', vat_rate=Decimal('.05'))
        self.assertEqual(row['vat_reserve']+row['revenue'], Decimal('1542300'))
        self.assertAlmostEqual(row['vat_reserve'], Decimal('73442.857142857'), places=5)
