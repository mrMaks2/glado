from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient


class OperatorCostReportTests(TestCase):
    def test_only_active_superuser_can_see_cost_report(self):
        client=APIClient()
        ordinary=get_user_model().objects.create_user(username='ordinary-costs')
        operator=get_user_model().objects.create_user(username='operator-costs', is_superuser=True, is_staff=True)
        client.force_authenticate(ordinary)
        self.assertEqual(client.get('/api/frontend/admin/resource-costs/').status_code, 403)
        client.force_authenticate(operator)
        result=client.get('/api/frontend/admin/resource-costs/')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['customers'], [])
        self.assertIn('это не итоговая прибыль', result.json()['scope'])
