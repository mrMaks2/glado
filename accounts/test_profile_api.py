import re
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import UserProfile


User = get_user_model()
CURRENT_PASSWORD = "Strong-pass-739!"
NEW_PASSWORD = "Another-pass-852!"


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="GlaDO <noreply@example.test>",
    FRONTEND_URL="https://frontend.example.test",
)
class ProfileApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="profile-user",
            email="profile@example.test",
            password=CURRENT_PASSWORD,
            first_name="Старое",
            is_active=True,
        )
        UserProfile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        cache.clear()
        mail.outbox.clear()

    def test_profile_updates_personal_data_and_keeps_email_until_confirmation(self):
        response = self.client.patch(
            "/api/frontend/profile/",
            {
                "username": "new-login",
                "first_name": "Максим",
                "last_name": "Тестов",
                "email": "New.Profile@Example.Test",
                "current_password": CURRENT_PASSWORD,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(self.user.username, "new-login")
        self.assertEqual(self.user.email, "profile@example.test")
        self.assertEqual(profile.pending_email, "new.profile@example.test")
        self.assertTrue(profile.email_verification_pending)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new.profile@example.test"])

        link = re.search(r"https://[^\s]+", mail.outbox[0].body).group(0)
        query = parse_qs(urlparse(link).query)
        verification = APIClient().post(
            "/api/frontend/auth/email/verify/",
            {"uid": query["uid"][0], "token": query["token"][0]},
            format="json",
        )
        self.assertEqual(verification.status_code, 200)
        self.user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(self.user.email, "new.profile@example.test")
        self.assertEqual(profile.pending_email, "")
        self.assertFalse(profile.email_verification_pending)

    def test_duplicate_login_and_email_are_rejected_case_insensitively(self):
        other = User.objects.create_user(username="taken-login", email="taken@example.test")
        UserProfile.objects.create(user=other, pending_email="reserved@example.test")

        login_response = self.client.patch(
            "/api/frontend/profile/",
            {"username": "TAKEN-LOGIN", "email": self.user.email},
            format="json",
        )
        email_response = self.client.patch(
            "/api/frontend/profile/",
            {"username": self.user.username, "email": "RESERVED@example.test"},
            format="json",
        )

        self.assertEqual(login_response.status_code, 409)
        self.assertEqual(email_response.status_code, 409)

    def test_password_change_requires_current_password_and_rotates_refresh(self):
        RefreshToken.for_user(self.user)
        wrong = self.client.post(
            "/api/frontend/profile/password/",
            {
                "current_password": "wrong",
                "password": NEW_PASSWORD,
                "password2": NEW_PASSWORD,
            },
            format="json",
        )
        self.assertEqual(wrong.status_code, 400)

        response = self.client.post(
            "/api/frontend/profile/password/",
            {
                "current_password": CURRENT_PASSWORD,
                "password": NEW_PASSWORD,
                "password2": NEW_PASSWORD,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(BlacklistedToken.objects.filter(token__user=self.user).exists())
        self.assertIn("glado_refresh", response.cookies)

    def test_name_update_does_not_cancel_a_pending_email(self):
        first = self.client.patch(
            "/api/frontend/profile/",
            {
                "username": self.user.username,
                "first_name": self.user.first_name,
                "email": "pending@example.test",
                "current_password": CURRENT_PASSWORD,
            },
            format="json",
        )
        self.assertEqual(first.status_code, 200)

        second = self.client.patch(
            "/api/frontend/profile/",
            {
                "username": self.user.username,
                "first_name": "Новое имя",
                "email": "pending@example.test",
            },
            format="json",
        )

        self.assertEqual(second.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.pending_email, "pending@example.test")
        self.assertTrue(self.user.profile.email_verification_pending)

    def test_unverified_active_user_can_request_verification_from_profile(self):
        profile = self.user.profile
        profile.email_verified_at = None
        profile.email_verification_pending = False
        profile.save(update_fields=["email_verified_at", "email_verification_pending"])

        response = self.client.post("/api/frontend/profile/email/verification/", format="json")

        self.assertEqual(response.status_code, 200, response.content)
        profile.refresh_from_db()
        self.assertTrue(profile.email_verification_pending)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertIn("/verify-email?", mail.outbox[0].body)

        link = re.search(r"https://[^\s]+", mail.outbox[0].body).group(0)
        query = parse_qs(urlparse(link).query)
        verification = APIClient().post(
            "/api/frontend/auth/email/verify/",
            {"uid": query["uid"][0], "token": query["token"][0]},
            format="json",
        )
        self.assertEqual(verification.status_code, 200, verification.content)
        profile.refresh_from_db()
        self.assertIsNotNone(profile.email_verified_at)
        self.assertFalse(profile.email_verification_pending)

    def test_profile_verification_request_uses_pending_email(self):
        profile = self.user.profile
        profile.pending_email = "pending@example.test"
        profile.email_verification_pending = True
        profile.save(update_fields=["pending_email", "email_verification_pending"])

        response = self.client.post("/api/frontend/profile/email/verification/", format="json")

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["pending@example.test"])

    def test_verified_email_does_not_send_another_verification(self):
        response = self.client.post("/api/frontend/profile/email/verification/", format="json")

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["already_verified"])
        self.assertEqual(len(mail.outbox), 0)

    def test_profile_verification_request_is_rate_limited(self):
        profile = self.user.profile
        profile.email_verified_at = None
        profile.email_verification_pending = False
        profile.save(update_fields=["email_verified_at", "email_verification_pending"])

        first = self.client.post("/api/frontend/profile/email/verification/", format="json")
        second = self.client.post("/api/frontend/profile/email/verification/", format="json")

        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 429, second.content)
        self.assertEqual(second.json()["code"], "email_rate_limited")
        self.assertEqual(len(mail.outbox), 1)
