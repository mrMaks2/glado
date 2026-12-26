from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from .financial_reports import normalize_operation


class FinancialAliasMethodologyTests(SimpleTestCase):
    def test_conflicting_alias_cannot_hide_a_fee_behind_zero(self):
        with self.assertRaises(ValidationError):
            normalize_operation({'rrdId':1,'rrDate':'2026-12-15','storageFee':0,'paidStorage':'12.34'})

    def test_equivalent_numeric_aliases_and_explicit_zero_are_preserved(self):
        result=normalize_operation({'rrdId':1,'rrDate':'2026-12-15','storageFee':'0.00','paidStorage':0})
        self.assertEqual(Decimal(result['values']['storage']),Decimal(0))

    def test_blank_alias_does_not_discard_an_explicit_amount(self):
        result=normalize_operation({'rrdId':1,'rrDate':'2026-12-15','storageFee':None,'paidStorage':'12.34'})
        self.assertEqual(Decimal(result['values']['storage']),Decimal('12.34'))
