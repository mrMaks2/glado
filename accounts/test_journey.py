from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from workspaces.services import get_or_create_personal_workspace
from accounts.models import ProductJourneyEvent


class JourneyEventTests(TestCase):
    def test_daily_client_events_are_deduplicated_scoped_and_cannot_forge_payment(self):
        user=get_user_model().objects.create_user(username='journey-user')
        workspace=get_or_create_personal_workspace(user)
        client=APIClient()
        client.force_authenticate(user)
        for _ in range(2):
            self.assertEqual(client.post('/api/frontend/journey/events/', {'event':'first_report_viewed'}, format='json').status_code, 200)
        self.assertEqual(ProductJourneyEvent.objects.filter(user=user, workspace=workspace).count(), 1)
        self.assertEqual(client.post('/api/frontend/journey/events/', {'event':'payment_succeeded'}, format='json').status_code, 400)
