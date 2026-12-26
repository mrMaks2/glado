import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Subscription, UserProfile
from accounts.legal import public_manifest
from workspaces.models import Membership, Organization, WorkspaceInvitation
from workspaces.services import get_or_create_personal_workspace


User = get_user_model()
STRONG_PASSWORD = "Strong-pass-739!"
NEW_PASSWORD = "Another-pass-852!"
AUTH_TEST_SETTINGS = {
    "DEBUG": True,
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "DEFAULT_FROM_EMAIL": "GlaDO <noreply@example.test>",
    "FRONTEND_URL": "https://frontend.example.test",
    "PASSWORD_RESET_TIMEOUT": 3600,
    "AUTH_EMAIL_RATE_LIMIT_SECONDS": 60,
    "CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
}


@override_settings(**AUTH_TEST_SETTINGS)
class EmailAuthFlowTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        cache.clear()
        mail.outbox.clear()

    def registration_payload(self, **changes):
        payload = {
            "username": "new-user",
            "email": "New.User@Example.Test",
            "first_name": "Новый",
            "last_name": "Пользователь",
            "password": STRONG_PASSWORD,
            "password2": STRONG_PASSWORD,
            "user_agreement": True,
            "business_use": True,
            "legal_version": public_manifest()["version"],
            "legal_digest": public_manifest()["digest"],
        }
        payload.update(changes)
        return payload

    def test_public_email_only_signup_supports_multiple_distinct_accounts(self):
        for index in range(2):
            address=f'public-signup-{index}@example.test'
            payload=self.registration_payload(email=address)
            payload.pop('username')
            response=self.client.post('/api/frontend/auth/register/',payload,format='json')
            self.assertEqual(response.status_code,201,response.json())
            self.assertEqual(User.objects.get(email=address).username,address)
        self.assertFalse(User.objects.filter(username='').exists())

    def link_data(self, message):
        link = re.search(r"https://[^\s]+", message.body).group(0)
        query = parse_qs(urlparse(link).query)
        return {"uid": query["uid"][0], "token": query["token"][0]}

    def register_user(self):
        response = self.client.post(
            "/api/frontend/auth/register/",
            self.registration_payload(),
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        return User.objects.get(username="new-user"), response

    def test_registration_requires_email(self):
        response = self.client.post(
            "/api/frontend/auth/register/",
            self.registration_payload(email=""),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="new-user").exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_registration_creates_inactive_user_and_sends_verification(self):
        user, response = self.register_user()

        self.assertFalse(user.is_active)
        self.assertEqual(user.email, "new.user@example.test")
        self.assertTrue(UserProfile.objects.get(user=user).email_verification_pending)
        self.assertTrue(response.json()["requires_email_verification"])
        self.assertNotIn("auth", response.json())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/verify-email?", mail.outbox[0].body)
        html_body = mail.outbox[0].alternatives[0].content
        self.assertIn("Подтвердите ваш email", html_body)
        self.assertIn("GlaDO", html_body)
        self.assertIn("/brand/glado-symbol.png", html_body)
        self.assertIn("#ff8fda", html_body)

    def test_signup_always_starts_one_free_trial_and_verification_keeps_its_deadline(self):
        started = timezone.now()
        response = self.client.post(
            "/api/frontend/auth/register/",
            self.registration_payload(plan="advanced", subscription_plan="advanced"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["subscription_plan"], "Пробный")
        self.assertEqual(response.json()["trial_days"], 14)
        user = User.objects.get(username="new-user")
        subscription = Subscription.objects.get(user=user)
        self.assertEqual(subscription.plan, "trial")
        self.assertTrue(subscription.is_active)
        self.assertGreaterEqual(subscription.end_date, started + timedelta(days=14))
        self.assertLessEqual(subscription.end_date, timezone.now() + timedelta(days=14))
        self.assertEqual(user.profile.subscription_end, subscription.end_date)
        self.assertEqual(user.profile.subscription_plan, "trial")
        self.assertFalse(user.is_active)
        verification = self.link_data(mail.outbox[0])
        for _ in range(2):
            verified = self.client.post("/api/frontend/auth/email/verify/", verification, format="json")
            self.assertEqual(verified.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        current = Subscription.objects.get(user=user)
        self.assertEqual(current.pk, subscription.pk)
        self.assertEqual(current.end_date, subscription.end_date)
        self.assertEqual(current.plan, "trial")
        self.assertTrue(current.is_active)

    def test_email_verification_activates_user_and_allows_login(self):
        user, _response = self.register_user()
        verification = self.link_data(mail.outbox[0])

        response = self.client.post("/api/frontend/auth/email/verify/", verification, format="json")

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        profile = UserProfile.objects.get(user=user)
        self.assertIsNotNone(profile.email_verified_at)
        self.assertFalse(profile.email_verification_pending)

        login_response = self.client.post(
            "/api/frontend/auth/login/",
            {"username": user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(login_response.status_code, 200)
        self.assertIn("access", login_response.json()["auth"])
        self.assertNotIn("refresh", login_response.json()["auth"])
        refresh_cookie = login_response.cookies["glado_refresh"]
        self.assertTrue(refresh_cookie["httponly"])
        self.assertEqual(refresh_cookie["samesite"], "Strict")
        account_cookie = login_response.cookies[f"glado_refresh_account_{user.id}"]
        self.assertTrue(account_cookie["httponly"])
        self.assertEqual(account_cookie.value, refresh_cookie.value)

    def test_invited_user_joins_existing_workspace_without_personal_workspace(self):
        owner = User.objects.create_user(
            username="inviting-owner",
            email="owner@example.test",
            password=STRONG_PASSWORD,
        )
        UserProfile.objects.create(user=owner, email_verified_at=timezone.now())
        Subscription.objects.create(
            user=owner,
            plan="advanced",
            end_date=timezone.now() + timedelta(days=30),
            is_active=True,
        )
        owner_workspace = get_or_create_personal_workspace(owner)
        WorkspaceInvitation.objects.create(
            workspace=owner_workspace,
            email="new.user@example.test",
            role="analyst",
            invited_by=owner,
        )

        user, _response = self.register_user()
        verification = self.link_data(mail.outbox[0])
        response = self.client.post("/api/frontend/auth/email/verify/", verification, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["joined_workspaces"], 1)
        membership = Membership.objects.get(user=user, is_active=True)
        self.assertEqual(membership.workspace, owner_workspace)
        self.assertEqual(membership.role, "analyst")
        self.assertFalse(Organization.objects.filter(owner=user).exists())
        self.client.force_authenticate(user)
        bootstrap = self.client.get("/api/frontend/bootstrap/")
        self.assertFalse(bootstrap.json()["tokens"]["can_manage"])
        token_response = self.client.post(
            "/api/frontend/tokens/",
            {"token_name": "Личный", "api_token_wb": "not-a-real-token"},
            format="json",
        )
        self.assertEqual(token_response.status_code, 403)
        self.assertEqual(get_or_create_personal_workspace(user), owner_workspace)
        self.assertFalse(Organization.objects.filter(owner=user).exists())

    def test_verified_user_can_log_in_with_email(self):
        user = User.objects.create_user(
            username="email-login-user",
            email="email-login@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())

        response = self.client.post(
            "/api/frontend/auth/login/",
            {"username": "EMAIL-LOGIN@example.test", "password": STRONG_PASSWORD},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json()["auth"])

    def test_refresh_rotates_http_only_cookie_and_rejects_body_token(self):
        user = User.objects.create_user(
            username="refresh-user",
            email="refresh@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())
        login = self.client.post(
            "/api/frontend/auth/login/",
            {"username": user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        old_refresh = login.cookies["glado_refresh"].value

        response = self.client.post("/api/frontend/auth/token/refresh/", {}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())
        self.assertNotIn("refresh", response.json())
        self.assertNotEqual(response.cookies["glado_refresh"].value, old_refresh)

        body_only_client = APIClient()
        rejected = body_only_client.post(
            "/api/frontend/auth/token/refresh/",
            {"refresh": old_refresh},
            format="json",
        )
        self.assertEqual(rejected.status_code, 401)

    def test_multiple_accounts_can_be_connected_and_switched_without_mixing_sessions(self):
        first_user = User.objects.create_user(
            username="first-account",
            email="first@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        second_user = User.objects.create_user(
            username="second-account",
            email="second@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=first_user, email_verified_at=timezone.now())
        UserProfile.objects.create(user=second_user, email_verified_at=timezone.now())

        first_login = self.client.post(
            "/api/frontend/auth/login/",
            {"username": first_user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        first_cookie_name = f"glado_refresh_account_{first_user.id}"
        second_cookie_name = f"glado_refresh_account_{second_user.id}"
        self.assertEqual(first_login.status_code, 200)
        self.assertIn(first_cookie_name, self.client.cookies)

        second_login = self.client.post(
            "/api/frontend/auth/login/",
            {"username": second_user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(second_login.status_code, 200)
        self.assertIn(first_cookie_name, self.client.cookies)
        self.assertIn(second_cookie_name, self.client.cookies)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {second_login.json()['auth']['access']}")

        accounts_response = self.client.get("/api/frontend/auth/accounts/")
        self.assertEqual(accounts_response.status_code, 200)
        accounts = accounts_response.json()["accounts"]
        self.assertEqual(accounts["active_id"], second_user.id)
        self.assertEqual(
            {item["id"] for item in accounts["items"]},
            {first_user.id, second_user.id},
        )

        switch_response = self.client.post(
            "/api/frontend/auth/accounts/switch/",
            {"account_id": first_user.id},
            format="json",
        )
        self.assertEqual(switch_response.status_code, 200)
        self.assertEqual(switch_response.json()["user"]["id"], first_user.id)
        self.assertEqual(
            switch_response.cookies["glado_refresh"].value,
            switch_response.cookies[first_cookie_name].value,
        )
        self.assertIn(second_cookie_name, self.client.cookies)

        first_access = switch_response.json()["auth"]["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {first_access}")
        bootstrap_response = self.client.get("/api/frontend/bootstrap/")
        self.assertEqual(bootstrap_response.status_code, 200)
        self.assertEqual(bootstrap_response.json()["user"]["id"], first_user.id)

        logout_response = self.client.post(
            "/api/frontend/auth/accounts/logout/",
            {"account_id": first_user.id},
            format="json",
        )
        self.assertEqual(logout_response.status_code, 200)
        self.assertTrue(logout_response.json()["has_active_account"])
        self.assertEqual(logout_response.json()["active_account_id"], second_user.id)
        self.assertEqual(logout_response.json()["user"]["id"], second_user.id)
        self.assertIn("access", logout_response.json()["auth"])
        self.assertEqual(logout_response.cookies[first_cookie_name]["max-age"], 0)
        self.assertIn(second_cookie_name, self.client.cookies)

        second_access = logout_response.json()["auth"]["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {second_access}")
        final_logout = self.client.post(
            "/api/frontend/auth/accounts/logout/",
            {"account_id": second_user.id},
            format="json",
        )
        self.assertEqual(final_logout.status_code, 200)
        self.assertFalse(final_logout.json()["has_active_account"])
        self.assertIsNone(final_logout.json()["active_account_id"])
        self.assertEqual(final_logout.cookies[second_cookie_name]["max-age"], 0)
        self.assertEqual(final_logout.cookies["glado_refresh"]["max-age"], 0)

    def test_logout_of_inactive_connected_account_keeps_current_session(self):
        first_user = User.objects.create_user(
            username="inactive-connected",
            email="inactive-connected@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        active_user = User.objects.create_user(
            username="current-connected",
            email="current-connected@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=first_user, email_verified_at=timezone.now())
        UserProfile.objects.create(user=active_user, email_verified_at=timezone.now())
        self.client.post(
            "/api/frontend/auth/login/",
            {"username": first_user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        active_login = self.client.post(
            "/api/frontend/auth/login/",
            {"username": active_user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {active_login.json()['auth']['access']}")

        response = self.client.post(
            "/api/frontend/auth/accounts/logout/",
            {"account_id": first_user.id},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["has_active_account"])
        self.assertEqual(response.json()["active_account_id"], active_user.id)
        self.assertNotIn("auth", response.json())
        self.assertEqual(response.cookies[f"glado_refresh_account_{first_user.id}"]["max-age"], 0)
        bootstrap_response = self.client.get("/api/frontend/bootstrap/")
        self.assertEqual(bootstrap_response.status_code, 200)
        self.assertEqual(bootstrap_response.json()["user"]["id"], active_user.id)

    def test_accounts_endpoint_migrates_an_existing_active_session_cookie(self):
        user = User.objects.create_user(
            username="legacy-session",
            email="legacy@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())
        login_response = self.client.post(
            "/api/frontend/auth/login/",
            {"username": user.username, "password": STRONG_PASSWORD},
            format="json",
        )
        account_cookie_name = f"glado_refresh_account_{user.id}"
        del self.client.cookies[account_cookie_name]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.json()['auth']['access']}")

        response = self.client.get("/api/frontend/auth/accounts/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["accounts"]["active_id"], user.id)
        self.assertIn(account_cookie_name, response.cookies)

    def test_invalid_verification_token_does_not_activate_user(self):
        user, _response = self.register_user()
        verification = self.link_data(mail.outbox[0])
        verification["token"] = "invalid-token"

        response = self.client.post("/api/frontend/auth/email/verify/", verification, format="json")

        self.assertEqual(response.status_code, 400)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_unverified_user_cannot_log_in(self):
        user, _response = self.register_user()

        response = self.client.post(
            "/api/frontend/auth/login/",
            {"username": user.username, "password": STRONG_PASSWORD},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertIn("Email не подтверждён", response.json()["error"])
        self.assertNotIn("auth", response.json())

    def test_case_insensitive_duplicate_email_is_rejected(self):
        self.register_user()

        response = self.client.post(
            "/api/frontend/auth/register/",
            self.registration_payload(username="another-user", email="NEW.USER@example.test"),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="another-user").exists())

    @patch("glado_project.frontend_api.send_email_verification", side_effect=RuntimeError("smtp unavailable"))
    def test_registration_rolls_back_if_verification_email_cannot_be_sent(self, _send_mock):
        response = self.client.post(
            "/api/frontend/auth/register/",
            self.registration_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, 503)
        self.assertFalse(User.objects.filter(username="new-user").exists())

    def test_verification_email_can_be_requested_again(self):
        user, _response = self.register_user()
        mail.outbox.clear()
        cache.clear()

        response = self.client.post(
            "/api/frontend/auth/email/resend/",
            {"email": user.email},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_verification_cannot_reactivate_an_administratively_disabled_account(self):
        user = User.objects.create_user(
            username="disabled-user",
            email="disabled@example.test",
            password=STRONG_PASSWORD,
            is_active=False,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now(), email_verification_pending=False)
        mail.outbox.clear()

        response = self.client.post(
            "/api/frontend/auth/email/resend/",
            {"email": user.email},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_password_reset_response_does_not_reveal_unknown_email(self):
        unknown_response = self.client.post(
            "/api/frontend/auth/password-reset/request/",
            {"email": "unknown@example.test"},
            format="json",
        )
        unknown_message = unknown_response.json()["message"]
        self.assertEqual(len(mail.outbox), 0)
        cache.clear()

        user = User.objects.create_user(
            username="active-user",
            email="active@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())
        known_response = self.client.post(
            "/api/frontend/auth/password-reset/request/",
            {"email": user.email},
            format="json",
        )

        self.assertEqual(known_response.status_code, 200)
        self.assertEqual(known_response.json()["message"], unknown_message)
        self.assertEqual(len(mail.outbox), 1)

    def test_password_reset_changes_password_and_revokes_refresh_tokens(self):
        user = User.objects.create_user(
            username="reset-user",
            email="reset@example.test",
            password=STRONG_PASSWORD,
            is_active=True,
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())
        RefreshToken.for_user(user)

        request_response = self.client.post(
            "/api/frontend/auth/password-reset/request/",
            {"email": user.email},
            format="json",
        )
        self.assertEqual(request_response.status_code, 200)
        reset_data = self.link_data(mail.outbox[0])

        response = self.client.post(
            "/api/frontend/auth/password-reset/confirm/",
            {**reset_data, "password": NEW_PASSWORD, "password2": NEW_PASSWORD},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.check_password(STRONG_PASSWORD))
        self.assertTrue(user.check_password(NEW_PASSWORD))
        self.assertTrue(BlacklistedToken.objects.filter(token__user=user).exists())

        reused_response = self.client.post(
            "/api/frontend/auth/password-reset/confirm/",
            {**reset_data, "password": STRONG_PASSWORD, "password2": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(reused_response.status_code, 400)


@override_settings(**AUTH_TEST_SETTINGS)
class ProfileApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        mail.outbox.clear()
        self.user = User.objects.create_user(
            username="profile-user",
            email="profile@example.test",
            password=STRONG_PASSWORD,
            first_name="Старое",
            last_name="Имя",
            is_active=True,
        )
        UserProfile.objects.create(
            user=self.user,
            email_verified_at=timezone.now(),
            email_verification_pending=False,
        )
        self.client.force_authenticate(self.user)

    def _verification_data(self):
        link = re.search(r"https://[^\s]+", mail.outbox[-1].body).group(0)
        query = parse_qs(urlparse(link).query)
        return {"uid": query["uid"][0], "token": query["token"][0]}

    def test_name_can_be_updated_without_password(self):
        response = self.client.patch(
            "/api/frontend/profile/",
            {"first_name": "Новое", "last_name": "Имя"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Новое")

    def test_login_and_email_change_require_current_password(self):
        response = self.client.patch(
            "/api/frontend/profile/",
            {"username": "new-login", "email": "new-profile@example.test"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "profile-user")
        self.assertEqual(self.user.email, "profile@example.test")

    def test_new_email_is_applied_only_after_verification(self):
        response = self.client.patch(
            "/api/frontend/profile/",
            {
                "username": "new-login",
                "email": "New-Profile@Example.Test",
                "first_name": "Новое",
                "last_name": "Имя",
                "current_password": STRONG_PASSWORD,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.user.refresh_from_db()
        profile = self.user.profile
        self.assertEqual(self.user.username, "new-login")
        self.assertEqual(self.user.email, "profile@example.test")
        self.assertEqual(profile.pending_email, "new-profile@example.test")
        self.assertTrue(profile.email_verification_pending)

        self.client.force_authenticate(user=None)
        verified = self.client.post(
            "/api/frontend/auth/email/verify/",
            self._verification_data(),
            format="json",
        )

        self.assertEqual(verified.status_code, 200)
        self.user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(self.user.email, "new-profile@example.test")
        self.assertEqual(profile.pending_email, "")
        self.assertFalse(profile.email_verification_pending)

    def test_password_change_checks_current_password_and_revokes_old_sessions(self):
        RefreshToken.for_user(self.user)
        wrong = self.client.post(
            "/api/frontend/profile/password/",
            {"current_password": "wrong", "password": NEW_PASSWORD, "password2": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(wrong.status_code, 400)

        response = self.client.post(
            "/api/frontend/profile/password/",
            {"current_password": STRONG_PASSWORD, "password": NEW_PASSWORD, "password2": NEW_PASSWORD},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json()["auth"])
        self.assertIn("glado_refresh", response.cookies)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(BlacklistedToken.objects.filter(token__user=self.user).exists())

    def test_password_cannot_be_reused(self):
        response = self.client.post(
            "/api/frontend/profile/password/",
            {"current_password": STRONG_PASSWORD, "password": STRONG_PASSWORD, "password2": STRONG_PASSWORD},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("отличаться", response.json()["error"])
