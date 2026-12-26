from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import TrafficSource


@override_settings(FRONTEND_URL="http://testserver")
class TrafficPresenceAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.browser_headers = {
            "HTTP_X_GLADO_ANALYTICS_CONSENT": "granted",
            "HTTP_X_GLADO_VISITOR_ID": str(uuid4()),
            "HTTP_X_GLADO_PAGE_URL": "http://testserver/",
            "HTTP_USER_AGENT": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
            ),
            "REMOTE_ADDR": "203.0.113.15",
        }

    @patch("glado_project.frontend_api.touch_online_visitor", return_value=1)
    def test_verified_browser_can_send_public_presence_heartbeat(self, touch_mock):
        response = self.client.post(
            reverse("frontend_api:traffic_presence"),
            {},
            format="json",
            **self.browser_headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response["Cache-Control"], "no-store")
        touch_mock.assert_called_once_with(self.browser_headers["HTTP_X_GLADO_VISITOR_ID"])
        self.assertFalse(TrafficSource.objects.exists())

    @patch("glado_project.frontend_api.touch_online_visitor")
    def test_unverified_client_cannot_create_presence(self, touch_mock):
        response = self.client.post(reverse("frontend_api:traffic_presence"), {}, format="json")

        self.assertEqual(response.status_code, 400)
        touch_mock.assert_not_called()

    @patch("glado_project.frontend_api.get_online_visitor_count", return_value=4)
    def test_online_count_is_available_to_staff_only(self, count_mock):
        user_model = get_user_model()
        regular_user = user_model.objects.create_user(username="traffic-user", password="test-password")
        staff_user = user_model.objects.create_user(
            username="traffic-staff",
            password="test-password",
            is_staff=True,
        )

        self.client.force_authenticate(user=regular_user)
        denied = self.client.get(reverse("frontend_api:traffic_online"))
        self.assertEqual(denied.status_code, 403)

        self.client.force_authenticate(user=staff_user)
        response = self.client.get(reverse("frontend_api:traffic_online"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["online_count"], 4)
        self.assertEqual(response["Cache-Control"], "no-store")
        count_mock.assert_called_once_with()

    @patch("glado_project.frontend_api.get_online_visitor_count", return_value=3)
    def test_realtime_payload_contains_online_count(self, _count_mock):
        user_model = get_user_model()
        staff_user = user_model.objects.create_user(
            username="traffic-realtime-staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_authenticate(user=staff_user)

        response = self.client.get(reverse("frontend_api:traffic_realtime"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["online_count"], 3)
