from datetime import timedelta
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import sync_token_catalog
from .alerts import collect_operational_alert_specs
from .models import AutomationPolicy, AutomationRun


class SignalMethodologyTests(TestCase):
    def setUp(self):
        self.user=User.objects.create_user(username='signal-methodology',is_staff=True)
        self.token=UserWBToken.objects.create(user=self.user,wb_api_token='demo-wb-token-signal',articul_numbers=['123456'])
        self.cabinet=sync_token_catalog(self.token)
        self.product=self.cabinet.cabinet_products.get(product__external_id='123456')
        self.client=APIClient(); self.client.force_authenticate(self.user)

    def test_stale_estimated_or_future_stock_never_creates_high_confidence_stock_alert(self):
        for age,quality in ((49,'actual'),(0,'estimated'),(-1,'actual')):
            ProductSnapshot.objects.all().delete()
            ProductSnapshot.objects.create(cabinet_product=self.product,stock=1,data_quality=quality,
                captured_at=timezone.now()-timedelta(hours=age))
            response=self.client.get('/api/frontend/dashboard/')
            self.assertEqual(response.status_code,200,response.content)
            self.assertFalse(any(item['kind']=='stock' for item in response.json()['attention']))

    def test_fresh_actual_stock_signal_exposes_its_threshold_and_time(self):
        ProductSnapshot.objects.create(cabinet_product=self.product,stock=1,captured_at=timezone.now())
        response=self.client.get('/api/frontend/dashboard/')
        signal=next(item for item in response.json()['attention'] if item['kind']=='stock')
        self.assertEqual(signal['threshold_units'],10)
        self.assertIn('observed_at',signal)
        self.assertEqual(signal['token_id'],self.token.pk)
        self.assertIn('cabinet='+str(self.token.pk),signal['actions'][0]['url'])

    def test_preview_does_not_hide_missing_successful_execution(self):
        policy=AutomationPolicy.objects.create(workspace=self.cabinet.workspace,cabinet=self.cabinet,
            automation_type='repricer',kill_switch=False)
        AutomationPolicy.objects.filter(pk=policy.pk).update(created_at=timezone.now()-timedelta(hours=3))
        AutomationRun.objects.create(policy=policy,status='preview')
        self.assertTrue(any(item['kind']==f'automation_stale_{policy.pk}' for item in collect_operational_alert_specs(workspace=self.cabinet.workspace)))
        AutomationRun.objects.create(policy=policy,status='applied')
        self.assertFalse(any(item['kind']==f'automation_stale_{policy.pk}' for item in collect_operational_alert_specs(workspace=self.cabinet.workspace)))

    def test_new_policy_is_not_immediately_reported_as_two_hours_stale(self):
        policy=AutomationPolicy.objects.create(workspace=self.cabinet.workspace,cabinet=self.cabinet,
            automation_type='repricer',kill_switch=False)
        self.assertFalse(any(item['kind']==f'automation_stale_{policy.pk}' for item in collect_operational_alert_specs(workspace=self.cabinet.workspace)))

    def test_product_detail_scopes_snapshots_to_requested_cabinet(self):
        other=UserWBToken.objects.create(user=self.user,token_name='other',wb_api_token='demo-wb-token-signal-2',articul_numbers=['123456'])
        other_cabinet=sync_token_catalog(other)
        ProductSnapshot.objects.create(cabinet_product=self.product,stock=10,price=100,captured_at=timezone.now())
        ProductSnapshot.objects.create(cabinet_product=other_cabinet.cabinet_products.get(product__external_id='123456'),stock=20,price=200,captured_at=timezone.now())
        mixed=self.client.get('/api/frontend/products/123456/').json()
        self.assertTrue(mixed['scope']['ambiguous'])
        selected=self.client.get('/api/frontend/products/123456/',{'token_id':self.token.pk}).json()
        self.assertFalse(selected['scope']['ambiguous'])
        self.assertTrue(all(row['token_id']==self.token.pk for row in selected['snapshots']))
        self.assertEqual(float(selected['snapshots'][0]['price']),100)
