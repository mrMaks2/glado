from django.test import SimpleTestCase
from .financial_reports import normalize_operation


class StorageAliasTests(SimpleTestCase):
    def test_supported_storage_aliases_preserve_cents_and_zero(self):
        for name in ('storageFee', 'storage_fee', 'paidStorage', 'paid_storage'):
            with self.subTest(name=name):
                result = normalize_operation({'rrdId': 1, 'rrDate': '2026-12-01', name: '12.50'})
                self.assertEqual(result['values']['storage'], '12.50')
        result = normalize_operation({'rrdId': 2, 'rrDate': '2026-12-01', 'paidStorage': 0})
        self.assertEqual(result['values']['storage'], '0')
