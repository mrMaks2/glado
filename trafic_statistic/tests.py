import json
import uuid

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import TrafficSource
from accounts.utils.traffic_analysis import get_traffic_stats
from middleware.traffic_tracking import is_human_browser_user_agent


WINDOWS_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
ANDROID_CHROME = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8 Pro) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Mobile Safari/537.36"
)


class BrowserClassifierTests(SimpleTestCase):
    def test_accepts_real_linux_and_mobile_browsers(self):
        user_agents = [
            WINDOWS_CHROME,
            ANDROID_CHROME,
            (
                "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:127.0) "
                "Gecko/20100101 Firefox/127.0"
            ),
            (
                "Mozilla/5.0 (Linux; Android 13; CUBOT X70) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Mobile Safari/537.36"
            ),
            (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 YaBrowser/24.6.0.0 Safari/537.36"
            ),
        ]

        for user_agent in user_agents:
            with self.subTest(user_agent=user_agent):
                self.assertTrue(is_human_browser_user_agent(user_agent))

    def test_rejects_bots_automation_and_non_browser_clients(self):
        user_agents = [
            "",
            "curl/8.8.0",
            "python-requests/2.32.3",
            "PostmanRuntime/7.39.0",
            (
                "Mozilla/5.0 (compatible; Googlebot/2.1; "
                "+http://www.google.com/bot.html)"
            ),
            (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "HeadlessChrome/126.0.0.0 Safari/537.36"
            ),
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.2",
            "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)",
            "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
        ]

        for user_agent in user_agents:
            with self.subTest(user_agent=user_agent):
                self.assertFalse(is_human_browser_user_agent(user_agent))


@override_settings(
    FRONTEND_URL="https://www.glado.systems",
    DOMAIN_NAME="https://www.glado.systems",
)
class TrafficTrackingTests(TestCase):
    def test_verification_and_reset_secrets_never_enter_attribution_storage(self):
        client=Client()
        client.get('/api/frontend/bootstrap/',**self.browser_headers(
            HTTP_X_GLADO_PAGE_URL='https://www.glado.systems/verify-email/?uid=private&token=secret&utm_source=pilot#private',
            HTTP_X_GLADO_REFERRER='https://mail.example/message?token=private'))
        row=TrafficSource.objects.get()
        self.assertEqual(row.landing_page,'https://www.glado.systems/verify-email/?utm_source=pilot')
        self.assertEqual(row.referer,'https://mail.example/message')
        self.assertNotIn('secret',str(client.session.items()))

    def browser_headers(self, visitor_id=None, user_agent=WINDOWS_CHROME, **extra):
        headers = {
            "HTTP_X_GLADO_ANALYTICS_CONSENT": "granted",
            "HTTP_USER_AGENT": user_agent,
            "HTTP_X_GLADO_VISITOR_ID": visitor_id or str(uuid.uuid4()),
            "HTTP_X_GLADO_PAGE_URL": (
                "https://www.glado.systems/"
                "?utm_source=yandex&utm_medium=cpc&utm_campaign=brand"
            ),
            "HTTP_X_GLADO_REFERRER": "https://yandex.ru/search/?text=glado",
            "REMOTE_ADDR": "203.0.113.10",
        }
        headers.update(extra)
        return headers

    def test_headerless_and_bot_requests_are_not_counted(self):
        Client().get(
            "/api/frontend/bootstrap/",
            HTTP_USER_AGENT=WINDOWS_CHROME,
            REMOTE_ADDR="203.0.113.10",
        )
        Client().get(
            "/api/frontend/bootstrap/",
            **self.browser_headers(user_agent="curl/8.8.0"),
        )

        self.assertEqual(TrafficSource.objects.count(), 0)

    def test_spa_landing_and_attribution_are_recorded_once_per_visitor(self):
        visitor_id = str(uuid.uuid4())
        client = Client()
        response = client.get(
            "/api/frontend/bootstrap/",
            **self.browser_headers(visitor_id=visitor_id, user_agent=ANDROID_CHROME),
        )
        self.assertEqual(response.status_code, 200)

        client.get(
            "/api/frontend/bootstrap/",
            **self.browser_headers(
                visitor_id=visitor_id,
                user_agent=WINDOWS_CHROME,
                REMOTE_ADDR="198.51.100.20",
            ),
        )

        self.assertEqual(TrafficSource.objects.count(), 1)
        visitor = TrafficSource.objects.get()
        self.assertTrue(visitor.is_human)
        self.assertEqual(visitor.visitor_id, visitor_id)
        self.assertEqual(visitor.utm_source, "yandex")
        self.assertEqual(visitor.utm_medium, "cpc")
        self.assertEqual(visitor.utm_campaign, "brand")
        self.assertEqual(visitor.referer, "https://yandex.ru/search/")
        self.assertTrue(visitor.landing_page.startswith("https://www.glado.systems/"))

    def test_people_with_same_ip_and_user_agent_remain_distinct(self):
        shared_headers = {
            "HTTP_X_GLADO_ANALYTICS_CONSENT": "granted",
            "HTTP_USER_AGENT": WINDOWS_CHROME,
            "HTTP_X_GLADO_PAGE_URL": "https://www.glado.systems/",
            "REMOTE_ADDR": "203.0.113.10",
        }
        for _ in range(2):
            Client().get(
                "/api/frontend/bootstrap/",
                HTTP_X_GLADO_VISITOR_ID=str(uuid.uuid4()),
                **shared_headers,
            )

        self.assertEqual(TrafficSource.objects.filter(is_human=True).count(), 2)

    def test_login_converts_the_pre_login_visitor(self):
        user = get_user_model().objects.create_user(
            username="traffic-user",
            password="safe-test-password",
        )
        visitor_id = str(uuid.uuid4())
        headers = self.browser_headers(visitor_id=visitor_id)
        client = Client()
        client.get("/api/frontend/bootstrap/", **headers)

        response = client.post(
            "/api/frontend/auth/login/",
            data=json.dumps(
                {"username": user.username, "password": "safe-test-password"}
            ),
            content_type="application/json",
            **headers,
        )

        self.assertEqual(response.status_code, 200)
        visitor = TrafficSource.objects.get(visitor_id=visitor_id)
        self.assertEqual(visitor.user_id, user.id)
        self.assertTrue(visitor.converted)
        self.assertIsNotNone(visitor.converted_at)

    def test_returning_user_login_merges_a_new_browser_visitor(self):
        user = get_user_model().objects.create_user(
            username="returning-traffic-user",
            password="safe-test-password",
        )
        TrafficSource.objects.create(
            user=user,
            visitor_id=str(uuid.uuid4()),
            session_key="old-browser-session",
            landing_page="https://www.glado.systems/",
            user_agent=WINDOWS_CHROME,
            is_human=True,
        )
        new_visitor_id = str(uuid.uuid4())
        headers = self.browser_headers(visitor_id=new_visitor_id)
        client = Client()
        client.get("/api/frontend/bootstrap/", **headers)

        response = client.post(
            "/api/frontend/auth/login/",
            data=json.dumps(
                {"username": user.username, "password": "safe-test-password"}
            ),
            content_type="application/json",
            **headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(TrafficSource.objects.filter(user=user).count(), 1)
        visitor = TrafficSource.objects.get(user=user)
        self.assertEqual(visitor.visitor_id, new_visitor_id)
        self.assertTrue(visitor.converted)

    def test_reports_exclude_historical_automation(self):
        common = {
            "landing_page": "https://www.glado.systems/",
            "utm_source": "direct",
            "utm_medium": "none",
        }
        TrafficSource.objects.create(
            visitor_id=str(uuid.uuid4()),
            session_key="human-session",
            user_agent=WINDOWS_CHROME,
            is_human=True,
            **common,
        )
        TrafficSource.objects.create(
            visitor_id=str(uuid.uuid4()),
            session_key="bot-session",
            user_agent="Googlebot/2.1",
            is_human=False,
            **common,
        )

        stats = get_traffic_stats(days=30)

        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["visitors"], 1)
        self.assertEqual(stats[0]["total_visits"], 1)

    def test_frontend_report_contract_returns_human_visitors(self):
        staff = get_user_model().objects.create_user(
            username="traffic-admin",
            password="safe-test-password",
            is_staff=True,
        )
        common = {
            "landing_page": "https://www.glado.systems/",
            "utm_source": "direct",
            "utm_medium": "none",
        }
        TrafficSource.objects.create(
            visitor_id=str(uuid.uuid4()),
            session_key="report-human-session",
            user_agent=WINDOWS_CHROME,
            is_human=True,
            **common,
        )
        TrafficSource.objects.create(
            visitor_id=str(uuid.uuid4()),
            session_key="report-bot-session",
            user_agent="GPTBot/1.2",
            is_human=False,
            **common,
        )
        access_token = str(RefreshToken.for_user(staff).access_token)

        response = Client().get(
            "/api/frontend/traffic/stats/?period=9999",
            HTTP_AUTHORIZATION=f"Bearer {access_token}",
            **self.browser_headers(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["period_days"], 365)
        self.assertEqual(payload["summary"]["total_visitors"], 1)
        self.assertEqual(payload["sources"][0]["visitors"], 1)
