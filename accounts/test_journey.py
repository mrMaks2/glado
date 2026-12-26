from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from workspaces.services import get_or_create_personal_workspace
from accounts.models import ProductJourneyEvent
from accounts.journey import record_server_event
from django.db import DatabaseError
from unittest.mock import patch
from django.core.cache import cache


class JourneyEventTests(TestCase):
    def test_completed_sync_records_a_server_fact_even_with_queryset_update(self):
        from datetime import timedelta
        from django.utils import timezone
        from accounts.models import Subscription, UserProfile
        from api_tokens.models import UserWBToken
        from statistics_app.tasks import mark_initial_sync_completed
        user=get_user_model().objects.create_user(username='sync-journey')
        UserProfile.objects.get_or_create(user=user)
        get_or_create_personal_workspace(user)
        Subscription.objects.create(user=user,plan='trial',is_active=True,end_date=timezone.now()+timedelta(days=14))
        token=UserWBToken.objects.create(user=user,wb_api_token='synthetic-sync-fixture',initial_sync_status='running')
        mark_initial_sync_completed(token)
        token.refresh_from_db()
        self.assertEqual(token.initial_sync_status,'completed')
        mark_initial_sync_completed(token)
        self.assertEqual(ProductJourneyEvent.objects.filter(user=user,event='sync_ready',source='server').count(),1)

    def setUp(self):
        cache.clear()

    def test_public_consent_payload_and_server_fact_boundaries(self):
        client = APIClient()
        url = '/api/frontend/journey/events/'
        self.assertFalse(client.post(url, {'event':'landing_view'}, format='json').json()['recorded'])
        self.assertEqual(ProductJourneyEvent.objects.count(), 0)
        client.credentials(HTTP_X_GLADO_ANALYTICS_CONSENT='granted', HTTP_X_GLADO_VISITOR_ID='d231f6f7-8eb9-4c72-9b9e-7248fb77fe90')
        for _ in range(2):
            self.assertEqual(client.post(url, {'event':'landing_view'}, format='json').status_code, 200)
        row = ProductJourneyEvent.objects.get()
        self.assertIsNone(row.user_id)
        self.assertEqual(row.source, 'client')
        self.assertEqual(len(row.visit_hash), 64)
        self.assertNotIn('d231f6f7', row.visit_hash)
        for name in ("example_open","example_step","example_decision","guide_play","welcome_play","scenario_selected"):
            self.assertEqual(client.post(url, {"event":name}, format="json").status_code,200)
        for event in ('email_verified','cabinet_connected','sync_ready','verified_action','payment_succeeded','renewal'):
            self.assertEqual(client.post(url, {'event':event}, format='json').status_code,400)
        self.assertEqual(client.post(url, {'event':'landing_view','token':'never-store-this'}, format='json').status_code,400)
        self.assertEqual(client.post(url, {'event':'first_useful_report'}, format='json').status_code,403)

    def test_server_milestones_are_deduplicated_and_failure_cannot_break_primary_operation(self):
        user = get_user_model().objects.create_user(username='server-journey')
        workspace = get_or_create_personal_workspace(user)
        for _ in range(2):
            record_server_event(user, 'payment_succeeded', workspace=workspace)
        self.assertEqual(ProductJourneyEvent.objects.filter(event='payment_succeeded',source='server').count(),1)
        with patch('accounts.journey._record',side_effect=DatabaseError('not persisted')):
            self.assertIsNone(record_server_event(user,'renewal',workspace=workspace))
        self.assertEqual(get_user_model().objects.filter(pk=user.pk).count(),1)

    def test_vitals_reject_private_payloads_and_store_latest_numeric_sample_only(self):
        from accounts.models import WebVitalSample
        client=APIClient()
        url='/api/frontend/journey/vitals/'
        body={'sample_id':'v6-example-sample','metric':'LCP','value':1234.5,'device':'mobile'}
        self.assertFalse(client.post(url,body,format='json').json()['recorded'])
        client.credentials(HTTP_X_GLADO_ANALYTICS_CONSENT='granted',HTTP_X_GLADO_VISITOR_ID='d231f6f7-8eb9-4c72-9b9e-7248fb77fe90')
        self.assertEqual(client.post(url,{**body,'url':'private-report'},format='json').status_code,400)
        self.assertEqual(client.post(url,{**body,'metric':[]},format='json').status_code,400)
        for value in (1234.5,1456.5):
            self.assertEqual(client.post(url,{**body,'value':value},format='json').status_code,200)
        self.assertEqual(WebVitalSample.objects.get().value,1456.5)

    def test_optional_cache_outage_does_not_turn_public_telemetry_into_500(self):
        client = APIClient()
        client.credentials(
            HTTP_X_GLADO_ANALYTICS_CONSENT='granted',
            HTTP_X_GLADO_VISITOR_ID='d231f6f7-8eb9-4c72-9b9e-7248fb77fe90',
        )
        with patch.object(cache, 'add', return_value=None), patch.object(
            cache, 'incr', return_value=None
        ):
            event = client.post(
                '/api/frontend/journey/events/', {'event': 'landing_view'}, format='json'
            )
            vital = client.post(
                '/api/frontend/journey/vitals/',
                {
                    'sample_id': 'v6-cache-outage',
                    'metric': 'LCP',
                    'value': 1234.5,
                    'device': 'mobile',
                },
                format='json',
            )
        self.assertEqual(event.status_code, 200)
        self.assertEqual(vital.status_code, 200)

    def test_daily_client_events_are_deduplicated_scoped_and_cannot_forge_payment(self):
        user=get_user_model().objects.create_user(username='journey-user')
        workspace=get_or_create_personal_workspace(user)
        client=APIClient()
        client.credentials(HTTP_X_GLADO_ANALYTICS_CONSENT='granted',HTTP_X_GLADO_VISITOR_ID='d231f6f7-8eb9-4c72-9b9e-7248fb77fe90')
        client.force_authenticate(user)
        for _ in range(2):
            self.assertEqual(client.post('/api/frontend/journey/events/', {'event':'first_report_viewed'}, format='json').status_code, 200)
        self.assertEqual(ProductJourneyEvent.objects.filter(user=user, workspace=workspace).count(), 1)
        self.assertEqual(client.post('/api/frontend/journey/events/', {'event':'payment_succeeded'}, format='json').status_code, 400)
