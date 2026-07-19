from django.test import TestCase, override_settings
from django.urls import reverse


class HealthViewTests(TestCase):
    def test_health_endpoint(self):
        response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_readiness_checks_database_and_cache(self):
        response = self.client.get(reverse("readiness"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ready")

    @override_settings(METRICS_TOKEN="monitoring-secret")
    def test_metrics_are_hidden_and_require_bearer_token(self):
        self.assertEqual(self.client.get(reverse("metrics")).status_code, 404)

        response = self.client.get(reverse("metrics"), HTTP_AUTHORIZATION="Bearer monitoring-secret")

        self.assertEqual(response.status_code, 200)
        self.assertIn("glado_celery_queue_length", response.content.decode())
