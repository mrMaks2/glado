import base64
import json
from datetime import datetime, timedelta
from unittest.mock import patch
from types import SimpleNamespace

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Subscription, UserProfile
from common.wb_api import (
    WBAPIError,
    WB_TOKEN_CATEGORY_BITS,
    inspect_wb_token_permissions,
    resolve_wb_seller_id,
    resolve_wb_seller_id_from_token_value,
    validate_glado_wb_token,
    wb_authorization_headers,
    wb_rate_limit_context,
    wb_token_access_profile,
    wb_request,
)
from glado_project.frontend_api import build_article_suggestions, get_all_wb_articles, get_base_options

from .models import UserWBToken
from .security import token_fingerprint
from .services import (
    TokenSyncAlreadyRunning,
    reconcile_stale_token_sync,
    schedule_token_initial_sync,
    schedule_token_missing_sync,
    token_sync_gap,
)


def make_wb_token(*, categories=None, read_only=False, acc=1):
    scope = 0
    for category in categories or WB_TOKEN_CATEGORY_BITS:
        scope |= 1 << WB_TOKEN_CATEGORY_BITS[category]
    if read_only:
        scope |= 1 << 30
    payload = {
        "acc": acc,
        "t": False,
        "s": scope,
        "exp": int((datetime.now() + timedelta(days=30)).timestamp()),
    }
    if acc == 3:
        payload["for"] = "self"
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


class WBTokenPermissionTests(TestCase):
    @patch.dict("os.environ", {"WB_SIMULATOR_URL": "http://127.0.0.1:8099", "WB_SIMULATOR_ALLOWED_HOSTS": "127.0.0.1"})
    def test_signed_fixture_keeps_demo_features_only_in_the_isolated_simulator(self):
        from wb_simulator.tokens import issue_token
        fixture = SimpleNamespace(wb_api_token=issue_token(9001), token_type="test",
            token_permissions=list(WB_TOKEN_CATEGORY_BITS), token_read_only=False, last_auth_error="")
        profile = wb_token_access_profile(fixture)
        self.assertIn("ab_tests", profile["capabilities"])
        self.assertTrue(profile["data_sync_allowed"])

    @patch.dict("os.environ", {"WB_SIMULATOR_URL": "http://127.0.0.1:8099", "WB_SIMULATOR_ALLOWED_HOSTS": "127.0.0.1"})
    def test_simulator_mode_does_not_enable_a_real_wb_test_token(self):
        fixture = SimpleNamespace(wb_api_token=make_wb_token(acc=2), token_type="test",
            token_permissions=list(WB_TOKEN_CATEGORY_BITS), token_read_only=False, last_auth_error="")
        self.assertEqual(wb_token_access_profile(fixture)["capabilities"], [])
        with self.assertRaises(ValidationError):
            validate_glado_wb_token(fixture.wb_api_token)

    @patch.dict("os.environ", {"WB_SIMULATOR_URL": ""})
    def test_synthetic_fixture_cannot_enable_features_or_reach_real_wb(self):
        from wb_simulator.tokens import issue_token
        from common.wb_transport import wb_transport_url
        fixture = SimpleNamespace(wb_api_token=issue_token(9001), token_type="test",
            token_permissions=list(WB_TOKEN_CATEGORY_BITS), token_read_only=False, last_auth_error="")
        self.assertEqual(wb_token_access_profile(fixture)["capabilities"], [])
        with self.assertRaises(ValueError):
            wb_transport_url("https://common-api.wildberries.ru/api/v1/seller-info", fixture.wb_api_token)

    def test_full_basic_token_is_accepted_without_service_secret(self):
        info = validate_glado_wb_token(make_wb_token())

        self.assertEqual(info["token_type"], "basic")
        self.assertTrue(info["is_basic"])
        self.assertFalse(info["read_only"])
        self.assertEqual(info["missing_categories"], [])

    def test_personal_token_is_rejected_for_cloud_service(self):
        with self.assertRaisesMessage(ValidationError, "Базовый токен"):
            validate_glado_wb_token(make_wb_token(acc=3))

    def test_basic_token_headers_never_include_service_secret(self):
        token = make_wb_token()

        headers = wb_authorization_headers(
            token,
            {"X-Client-Secret": "must-not-be-sent", "X-Test": "ok"},
        )

        self.assertEqual(headers["Authorization"], f"Bearer {token}")
        self.assertEqual(headers["X-Test"], "ok")
        self.assertNotIn("X-Client-Secret", headers)

    def test_basic_token_uses_reduced_rate_limit_tier(self):
        basic = wb_rate_limit_context(
            "https://content-api.wildberries.ru/content/v2/get/cards/list",
            make_wb_token(acc=1),
        )
        personal = wb_rate_limit_context(
            "https://content-api.wildberries.ru/content/v2/get/cards/list",
            make_wb_token(acc=3),
        )

        self.assertEqual(basic["token_type"], "basic")
        self.assertEqual(basic["interval"], 1800)
        self.assertEqual(personal["interval"], basic["interval"])

    @override_settings(WB_SERVICE_SECRET="server-held-test-secret")
    def test_legacy_service_setting_never_enables_partner_credentials_or_limits(self):
        headers = wb_authorization_headers(make_wb_token(), {"x-client-secret": "untrusted"})
        self.assertNotIn('X-Client-Secret', headers)
        self.assertNotIn('x-client-secret', headers)
        context = wb_rate_limit_context('https://content-api.wildberries.ru/content/v2/get/cards/list', make_wb_token())
        self.assertEqual(context['interval'], 1800)

    def test_service_token_is_rejected_at_signup_and_at_request_time(self):
        for token_type in (2, 3, 4):
            with self.subTest(token_type=token_type):
                with self.assertRaises(ValidationError):
                    validate_glado_wb_token(make_wb_token(acc=token_type))
                with self.assertRaises(ValidationError):
                    wb_authorization_headers(make_wb_token(acc=token_type))

    def test_read_only_token_is_rejected(self):
        with self.assertRaisesMessage(ValidationError, "Read Only"):
            validate_glado_wb_token(make_wb_token(read_only=True))

    def test_missing_categories_are_reported(self):
        token = make_wb_token(categories=["Контент", "Аналитика"])

        info = inspect_wb_token_permissions(token)

        self.assertIn("Цены и скидки", info["missing_categories"])
        with self.assertRaisesMessage(ValidationError, "отсутствуют категории"):
            validate_glado_wb_token(token)

    def test_partial_basic_token_can_be_inspected_for_individual_tools(self):
        info = validate_glado_wb_token(
            make_wb_token(categories=["Аналитика"]),
            require_full_access=False,
        )

        access = wb_token_access_profile(info)
        self.assertFalse(access["full_access"])
        self.assertTrue(access["data_sync_allowed"])
        self.assertIn("search_seo", access["capabilities"])
        self.assertNotIn("autobidder", access["capabilities"])
        self.assertIn("Продвижение", access["missing_categories"])

    @patch("common.wb_api.get_wb_seller_info", return_value={"sid": "seller-id-from-api"})
    def test_seller_id_is_parsed_from_wb_seller_info(self, seller_info_mock):
        seller_id = resolve_wb_seller_id_from_token_value(make_wb_token())

        self.assertEqual(seller_id, "seller-id-from-api")
        seller_info_mock.assert_called_once()

    @patch("common.wb_api.resolve_wb_seller_id_from_token_value")
    def test_saved_seller_id_has_priority(self, token_value_resolver_mock):
        token = type("Token", (), {"seller_id": "saved-seller-id", "wb_api_token": "token"})()

        seller_id = resolve_wb_seller_id(token)

        self.assertEqual(seller_id, "saved-seller-id")
        token_value_resolver_mock.assert_not_called()


class TokenCheckApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="token-check-user", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    @patch("glado_project.frontend_api.get_wb_seller_info", return_value={"sid": "seller-check"})
    def test_checks_token_without_saving_it_and_returns_resource_rights(self, seller_info_mock):
        response = self.client.post(
            "/api/frontend/tokens/check/",
            {"api_token_wb": make_wb_token(categories=["Аналитика", "Статистика"], read_only=True)},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["status"], "limited")
        self.assertEqual(payload["token"]["type"], "basic")
        self.assertEqual(payload["live_check"]["status"], "verified")
        self.assertTrue(next(item for item in payload["categories"] if item["name"] == "Аналитика")["read"])
        self.assertFalse(next(item for item in payload["categories"] if item["name"] == "Аналитика")["write"])
        resources = {item["key"]: item for item in payload["resources"]}
        self.assertTrue(resources["sales_funnel"]["read"])
        self.assertFalse(resources["repricer"]["read"])
        self.assertFalse(UserWBToken.objects.filter(user=self.user).exists())
        seller_info_mock.assert_called_once()


class TokenSoftDeleteSecurityTests(TestCase):
    def test_delete_keeps_credential_and_data_for_the_retention_window(self):
        user = User.objects.create_user(username="revoke-token-user")
        raw_token = make_wb_token()
        token = UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=raw_token,
            articul_numbers=["101"],
        )

        token.delete()
        token.refresh_from_db()

        self.assertFalse(token.is_active)
        self.assertIsNotNone(token.deleted_at)
        self.assertEqual(token.wb_api_token, raw_token)
        self.assertEqual(token.token_hash, token_fingerprint(raw_token))
        self.assertEqual(token.articul_numbers, ["101"])
        token.restore()
        token.refresh_from_db()

        self.assertTrue(token.is_active)
        self.assertIsNone(token.deleted_at)
        self.assertEqual(token.wb_api_token, raw_token)
        self.assertEqual(token.articul_numbers, ["101"])

    def test_restore_expires_after_the_retention_window(self):
        user = User.objects.create_user(username="expired-restore-user")
        token = UserWBToken.objects.create(user=user, wb_api_token=make_wb_token())
        token.delete()
        UserWBToken.objects.filter(pk=token.pk).update(
            deleted_at=timezone.now() - timedelta(days=7, seconds=1),
            is_active=False,
        )
        token.refresh_from_db()

        with self.assertRaisesMessage(ValidationError, "Срок восстановления токена истёк"):
            token.restore()

    def test_cleanup_physically_removes_data_after_the_retention_window(self):
        from api_tokens.tasks import cleanup_expired_tokens

        user = User.objects.create_user(username="cleanup-expired-token-user")
        token = UserWBToken.objects.create(user=user, wb_api_token=make_wb_token())
        token.delete()
        UserWBToken.objects.filter(pk=token.pk).update(
            deleted_at=timezone.now() - timedelta(days=7, seconds=1),
            is_active=False,
        )

        result = cleanup_expired_tokens()

        self.assertIn("Удалено 1", result)
        self.assertFalse(UserWBToken.objects.filter(pk=token.pk).exists())

    @patch("glado_project.frontend_api.sync_token_catalog")
    def test_restore_api_reactivates_the_same_record(self, sync_catalog_mock):
        user = User.objects.create_superuser(username="restore-api-user", password="test-password")
        raw_token = make_wb_token()
        token = UserWBToken.objects.create(
            user=user,
            token_name="Временный кабинет",
            wb_api_token=raw_token,
            articul_numbers=["202"],
        )
        token.delete()
        client = APIClient()
        client.force_authenticate(user)

        response = client.post(f"/api/frontend/tokens/{token.id}/restore/")

        self.assertEqual(response.status_code, 200, response.content)
        token.refresh_from_db()
        self.assertTrue(token.is_active)
        self.assertIsNone(token.deleted_at)
        self.assertEqual(token.articul_numbers, ["202"])
        self.assertEqual(response.json()["token"]["id"], token.id)
        sync_catalog_mock.assert_called_once()

    @patch("common.wb_api.requests.request")
    def test_soft_deleted_token_cannot_reach_wb_api(self, request_mock):
        user = User.objects.create_user(username="blocked-wb-request-user")
        raw_token = make_wb_token()
        token = UserWBToken.objects.create(user=user, wb_api_token=raw_token)
        token.delete()

        with self.assertRaisesMessage(ValueError, "токен отключён"):
            wb_request("GET", "https://common-api.wildberries.ru/api/v1/seller-info", raw_token)

        request_mock.assert_not_called()

    @patch("api_tokens.services.process_single_user_token.apply_async")
    def test_restore_backfill_is_limited_to_the_soft_delete_period(self, sync_task_mock):
        from api_tokens.services import schedule_token_restore_sync

        sync_task_mock.return_value = SimpleNamespace(id="restore-backfill")

        user = User.objects.create_user(username="restore-backfill-user")
        token = UserWBToken.objects.create(user=user, wb_api_token=make_wb_token())
        token.delete()
        deleted_at = timezone.now() - timedelta(days=2, hours=2)
        UserWBToken.objects.filter(pk=token.pk).update(deleted_at=deleted_at, is_active=False)
        token.restore()

        _, task, gap = schedule_token_restore_sync(token.id, deleted_at, now=timezone.now())

        self.assertIsNotNone(task)
        self.assertGreaterEqual(gap.missing_days, 2)
        options = sync_task_mock.call_args.kwargs
        self.assertEqual(options["kwargs"]["date_from"], gap.date_from.isoformat())
        self.assertEqual(options["kwargs"]["date_to"], gap.date_to.isoformat())

    def test_new_active_token_can_use_the_same_name_after_soft_delete(self):
        user = User.objects.create_user(username="replace-token-user")
        raw_token = make_wb_token()
        old = UserWBToken.objects.create(user=user, token_name="Основной", wb_api_token=raw_token)
        old.delete()

        replacement = UserWBToken.objects.create(user=user, token_name="Основной", wb_api_token=raw_token)

        self.assertNotEqual(old.id, replacement.id)
        self.assertIsNone(replacement.deleted_at)
        self.assertTrue(replacement.is_active)


class InitialTokenDataTests(TestCase):
    @patch("catalog.wb_catalog.wb_request")
    def test_all_articles_are_paginated_deduplicated_and_cleaned(self, request_mock):
        first_cards = [{"nmID": index} for index in range(1, 101)]
        request_mock.side_effect = [
            {
                "cards": first_cards,
                "cursor": {"total": 100, "updatedAt": "2026-07-16T00:00:00Z", "nmID": 100},
            },
            {
                "cards": [{"nmID": 100}, {"nmID": 101}, {"nmID": 0}, {"nmID": "bad"}],
                "cursor": {"total": 4, "updatedAt": "2026-07-16T00:00:01Z", "nmID": 101},
            },
        ]

        articles = get_all_wb_articles(make_wb_token())

        self.assertEqual(articles, list(range(1, 102)))
        self.assertEqual(request_mock.call_count, 2)
        self.assertFalse(request_mock.call_args_list[0].kwargs["use_cache"])

    def test_article_dropdown_contains_token_articles_before_stats_finish(self):
        user = User.objects.create_user(username="initial-sync-user")
        Subscription.objects.create(user=user, plan="trial", end_date=timezone.now()+timedelta(days=1))
        UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
        )

        suggestions = build_article_suggestions(user)

        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["article"], "12345678")
        self.assertEqual(suggestions[0]["product_name"], "")

        token_option = get_base_options(user)["tokens"][0]
        self.assertEqual(token_option["value"], str(token_option["id"]))
        self.assertEqual(token_option["label"], token_option["name"])
        self.assertEqual(token_option["articul_numbers"], [12345678])

    @patch("api_tokens.services.process_single_user_token.apply_async")
    def test_initial_sync_is_scheduled_for_the_exact_token(self, apply_async_mock):
        apply_async_mock.return_value.id = "task-123"
        user = User.objects.create_user(username="sync-scheduler-user")
        token = UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
            has_jem=True,
        )

        schedule_token_initial_sync(token)

        token.refresh_from_db()
        self.assertEqual(token.initial_sync_status, "pending")
        self.assertEqual(token.initial_sync_task_id, "task-123")
        apply_async_mock.assert_called_once_with(args=[token.id, 30])

        token.has_jem = False
        token.save(update_fields=["has_jem"])
        apply_async_mock.reset_mock()
        schedule_token_initial_sync(token)
        apply_async_mock.assert_called_once_with(args=[token.id, 7])


class PerTokenProductLimitTests(TestCase):
    def account(self, plan):
        user = User.objects.create_user(username=f"catalog-{plan}")
        UserProfile.objects.get_or_create(user=user, defaults={"subscription_plan": plan})
        Subscription.objects.create(user=user, plan=plan, end_date=timezone.now() + timedelta(days=5))
        self.client = APIClient()
        self.client.force_authenticate(user)
        return user

    def suggestions(self, **params):
        response = self.client.get("/api/frontend/articles/", params)
        self.assertEqual(response.status_code, 200)
        return response.json()["articles"]

    def test_limit_is_independent_for_every_token_before_first_sync(self):
        from statistics_app.history_sync import eligible

        for plan, cabinets, limit in (("trial", 1, 100), ("beginner", 2, 500), ("advanced", 5, 2000)):
            with self.subTest(plan=plan):
                user = self.account(plan)
                expected = set()
                for index in range(cabinets):
                    start = 100000 * (index + 1)
                    articles = list(range(start, start + limit + 1))
                    token = UserWBToken.objects.create(
                        user=user, token_name=f"Shop {index}", wb_api_token=f"synthetic-{plan}-{index}",
                        articul_numbers=[start, *articles], has_jem=bool(index % 2),
                    )
                    expected.update(map(str, articles[:limit]))
                    self.assertEqual(eligible(token, token.articul_numbers), articles[:limit])
                options = get_base_options(user)["tokens"]
                self.assertEqual([t["articles_count"] for t in options], [limit] * cabinets)
                self.assertTrue(all(len(t["articul_numbers"]) <= 100 for t in options))
                self.assertEqual({row["article"] for row in self.suggestions()}, expected)
                self.assertEqual(len(self.suggestions(token_id=token.id)), limit)
                self.assertEqual(self.suggestions(q=articles[-1]), [])
                self.assertEqual(self.suggestions(q=articles[-2], token_id=token.id)[0]["article"], str(articles[-2]))
                self.assertEqual(len(self.suggestions(limit=3)), 3)

    def test_upgrade_recovers_only_confirmed_catalogue(self):
        from catalog.services import normalized_article_ids, sync_token_catalog
        from accounts.entitlements import plan_limit
        user = self.account("trial")
        token = UserWBToken.objects.create(user=user, token_name="Upgrade", wb_api_token="synthetic-upgrade",
                                           articul_numbers=list(range(1, 1502)))
        cabinet = sync_token_catalog(token)
        self.assertEqual(len(normalized_article_ids(token)), 100)
        sub = user.subscription
        sub.plan = "advanced"
        sub.save(update_fields=["plan"])
        token.refresh_from_db()
        self.assertEqual(normalized_article_ids(token), list(map(str, range(1,1502))))
        self.assertEqual(plan_limit(user, "auto_reply_skus"), 1500)
        sub.legacy_limits_until = timezone.now() + timedelta(hours=1)
        sub.save(update_fields=["legacy_limits_until"])
        token.refresh_from_db()
        self.assertEqual(len(normalized_article_ids(token)), 1501)
        cabinet.sync_states.update(status="partial")
        token.refresh_from_db()
        self.assertEqual(len(normalized_article_ids(token)), 100)
        sub.is_active = False
        sub.save(update_fields=["is_active"])
        token.refresh_from_db()
        self.assertEqual(normalized_article_ids(token), [])

    def test_synced_products_respect_downgrade_and_do_not_lose_saved_source(self):
        from catalog.services import sync_token_catalog

        user = self.account("beginner")
        token = UserWBToken.objects.create(user=user, token_name="A", wb_api_token="synthetic-A",
                                           articul_numbers=list(range(1, 102)))
        sync_token_catalog(token)
        self.assertEqual(len(self.suggestions()), 101)
        subscription = user.subscription
        subscription.plan = "trial"
        subscription.save(update_fields=["plan"])
        self.assertEqual(len(self.suggestions()), 100)
        self.assertEqual(self.suggestions(q="101"), [])
        token.refresh_from_db()
        self.assertEqual(len(token.articul_numbers), 101)
        sync_token_catalog(token)
        self.assertEqual(len(self.suggestions()), 100)
        subscription.plan = "beginner"
        subscription.save(update_fields=["plan"])
        self.assertEqual(len(self.suggestions()), 101)
        self.assertEqual(self.client.get("/api/frontend/dashboard/").json()["cabinets"][0]["products_count"], 101)

    def test_shared_article_has_only_eligible_cabinets_and_their_own_metadata(self):
        from catalog.services import sync_token_catalog
        from statistics_app.models import Statics

        user = self.account("beginner")
        first, second = [
            UserWBToken.objects.create(user=user, token_name=name, wb_api_token=f"synthetic-{name}",
                                       articul_numbers=articles, has_jem=jem)
            for name, articles, jem in (("A", [11, 12], False), ("B", [11, 13], True))
        ]
        for token in (first, second):
            sync_token_catalog(token)
            for article in ("11", "13"):
                Statics.objects.create(user=user, token=token, token_name=token.token_name, date=timezone.localdate(),
                                       article_number_WB=article, product_name=f"Item {token.token_name}-{article}")
        self.assertEqual(len(self.suggestions()), 3)
        self.assertCountEqual(self.suggestions(q="11")[0]["token_ids"], [str(first.id), str(second.id)])
        self.assertEqual(self.suggestions(token_id=first.id, q="13"), [])
        self.assertEqual(self.suggestions(token_id="invalid"), [])
        for token in (first, second):
            row, = self.suggestions(cabinet=token.id, q="11")
            self.assertEqual(row["token_ids"], [str(token.id)])
            self.assertEqual(row["token_names"], [token.token_name])
            self.assertEqual(row["product_name"], f"Item {token.token_name}-11")


class MissingTokenSyncTests(TestCase):
    @patch("api_tokens.services.process_single_user_token.apply_async")
    def test_missing_sync_uses_exact_gap_instead_of_initial_window(self, apply_async_mock):
        apply_async_mock.return_value.id = "backfill-task-123"
        now = timezone.make_aware(datetime(2026, 7, 20, 13, 58))
        user = User.objects.create_user(username="backfill-user")
        token = UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
            articles_synced_at=now - timedelta(days=3),
            initial_sync_status="completed",
        )
        from catalog.services import sync_token_catalog

        cabinet = sync_token_catalog(token)
        cabinet.last_synced_at = now - timedelta(days=3, hours=2, minutes=18)
        cabinet.save(update_fields=["last_synced_at"])

        token, task, gap = schedule_token_missing_sync(token.id, now=now)

        self.assertEqual(task.id, "backfill-task-123")
        self.assertEqual(gap.elapsed_label, "74 ч 18 мин")
        self.assertEqual(gap.missing_days, 3)
        self.assertEqual(gap.date_from.isoformat(), "2026-07-17")
        self.assertEqual(gap.date_to.isoformat(), "2026-07-19")
        apply_async_mock.assert_called_once_with(
            args=[token.id, 3],
            kwargs={"date_from": "2026-07-17", "date_to": "2026-07-19"},
        )
        token.refresh_from_db()
        self.assertEqual(token.initial_sync_status, "pending")

        with self.assertRaises(TokenSyncAlreadyRunning):
            schedule_token_missing_sync(token.id, now=now)

    def test_sync_gap_reports_real_hours_and_minutes(self):
        now = timezone.make_aware(datetime(2026, 7, 20, 13, 58))
        token = type(
            "Token",
            (),
            {
                "cabinet": type("Cabinet", (), {"last_synced_at": now - timedelta(hours=73, minutes=18)})(),
                "articles_synced_at": None,
                "initial_sync_completed_at": None,
                "created_at": now,
            },
        )()

        gap = token_sync_gap(token, now=now)

        self.assertTrue(gap.is_stale)
        self.assertEqual(gap.elapsed_label, "73 ч 18 мин")
        self.assertEqual(gap.missing_days, 3)

    def test_orphaned_running_sync_becomes_retryable_after_timeout(self):
        now = timezone.make_aware(datetime(2026, 7, 24, 10, 0))
        user = User.objects.create_user(username="stale-sync-user")
        token = UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
            initial_sync_status="running",
            initial_sync_started_at=now - timedelta(minutes=31),
        )

        changed = reconcile_stale_token_sync(token, now=now)

        self.assertTrue(changed)
        token.refresh_from_db()
        self.assertEqual(token.initial_sync_status, "failed")
        self.assertIn("не завершилась за 30 минут", token.initial_sync_error)
        self.assertEqual(token.initial_sync_completed_at, now)

    def test_recent_running_sync_is_not_interrupted(self):
        now = timezone.make_aware(datetime(2026, 7, 24, 10, 0))
        user = User.objects.create_user(username="active-sync-user")
        token = UserWBToken.objects.create(
            user=user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
            initial_sync_status="running",
            initial_sync_started_at=now - timedelta(minutes=10),
        )

        changed = reconcile_stale_token_sync(token, now=now)

        self.assertFalse(changed)
        token.refresh_from_db()
        self.assertEqual(token.initial_sync_status, "running")


class MissingTokenSyncApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="sync-api-user", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=[12345678],
            articles_synced_at=timezone.now() - timedelta(days=3),
            initial_sync_status="completed",
        )
        from catalog.services import sync_token_catalog

        self.cabinet = sync_token_catalog(self.token)
        self.cabinet.last_synced_at = timezone.now() - timedelta(days=3)
        self.cabinet.save(update_fields=["last_synced_at"])

    @patch("api_tokens.services.process_single_user_token.apply_async")
    @patch("glado_project.frontend_api.check_redis_connection", return_value=True)
    def test_stale_token_can_sync_only_the_missing_dates(self, _redis_mock, apply_async_mock):
        apply_async_mock.return_value.id = "api-backfill-task"

        response = self.client.post(f"/api/frontend/tokens/{self.token.id}/sync-missing/")

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["missing_days"], 3)
        self.assertEqual(response.json()["task_id"], "api-backfill-task")
        apply_async_mock.assert_called_once_with(
            args=[self.token.id, 3],
            kwargs={
                "date_from": response.json()["date_from"],
                "date_to": response.json()["date_to"],
            },
        )

    @patch("glado_project.frontend_api.check_redis_connection", return_value=True)
    def test_recent_token_does_not_start_redundant_backfill(self, _redis_mock):
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=24)
        self.cabinet.save(update_fields=["last_synced_at"])

        response = self.client.post(f"/api/frontend/tokens/{self.token.id}/sync-missing/")

        self.assertEqual(response.status_code, 409)


class TokenSellerIDPersistenceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="seller-id-user",
            email="seller-id@example.test",
            password="test-password",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    @patch("glado_project.frontend_api.schedule_token_initial_sync", return_value=None)
    @patch("glado_project.frontend_api.resolve_wb_seller_id_from_token_value", return_value="trial")
    @patch("glado_project.frontend_api.get_all_wb_articles", return_value=list(range(10001, 10251)))
    @patch("glado_project.frontend_api.check_redis_connection", return_value=True)
    def test_partial_catalog_discloses_active_count_and_keeps_source(self, *_):
        self.user.is_superuser = self.user.is_staff = False
        self.user.save()
        from accounts.models import Subscription, UserProfile
        from django.utils import timezone
        from datetime import timedelta
        UserProfile.objects.get_or_create(user=self.user, defaults={"subscription_plan": "trial"})
        Subscription.objects.create(user=self.user, plan="trial", is_active=True,
                                    end_date=timezone.now()+timedelta(days=14))
        response = self.client.post("/api/frontend/tokens/", {
            "api_token_wb": make_wb_token(), "token_name": "Проба", "has_jem": False,
        }, format="json")
        self.assertEqual(response.status_code, 201)
        token = UserWBToken.objects.get(user=self.user)
        self.assertEqual(len(token.articul_numbers), 250)
        self.assertEqual(token.cabinet.cabinet_products.filter(is_active=True).count(), 100)
        self.assertEqual(response.json()["articles_count"], 100)
        self.assertEqual(response.json()["catalog_count"], 250)
        self.assertEqual(response.json()["tokens"]["active"][0]["catalog_count"], 250)
        self.assertEqual(response.json()["tokens"]["active"][0]["articles_count"], 100)
        self.assertIn("100 из 250", response.json()["message"])

    @patch("glado_project.frontend_api.schedule_token_initial_sync", return_value=None)
    @patch("glado_project.frontend_api.resolve_wb_seller_id_from_token_value", return_value="seller-uuid-from-wb")
    @patch("glado_project.frontend_api.get_all_wb_articles", return_value=[12345678])
    @patch("glado_project.frontend_api.check_redis_connection", return_value=True)
    def test_seller_id_is_saved_when_token_is_created(
        self,
        _redis_mock,
        _articles_mock,
        seller_id_mock,
        _sync_mock,
    ):
        response = self.client.post(
            "/api/frontend/tokens/",
            {
                "api_token_wb": make_wb_token(),
                "token_name": "Основной",
                "has_jem": False,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        token = UserWBToken.objects.get(user=self.user, token_name="Основной")
        self.assertEqual(token.seller_id, "seller-uuid-from-wb")
        self.assertEqual(token.articul_numbers, [12345678])
        seller_id_mock.assert_called_once_with(token.wb_api_token)

    @patch("glado_project.frontend_api.schedule_token_initial_sync")
    @patch("glado_project.frontend_api.resolve_wb_seller_id_from_token_value", return_value="limited-seller")
    @patch("glado_project.frontend_api.get_all_wb_articles")
    @patch("glado_project.frontend_api.check_redis_connection", return_value=True)
    def test_partial_token_without_articles_is_saved_without_data_sync(
        self,
        _redis_mock,
        articles_mock,
        _seller_id_mock,
        sync_mock,
    ):
        response = self.client.post(
            "/api/frontend/tokens/",
            {
                "api_token_wb": make_wb_token(categories=["Аналитика"]),
                "token_name": "Ограниченный",
                "has_jem": False,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertIn("ограниченными правами", response.json()["message"])
        self.assertTrue(response.json()["warning"])
        token = UserWBToken.objects.get(user=self.user, token_name="Ограниченный")
        self.assertEqual(token.initial_sync_status, "completed")
        self.assertTrue(response.json()["token"]["permission_bypass"])
        self.assertIn("autobidder", response.json()["token"]["capabilities"])
        self.assertEqual(
            response.json()["token"]["feature_missing_permissions"]["autobidder"],
            ["Продвижение"],
        )
        articles_mock.assert_not_called()
        sync_mock.assert_not_called()

    def test_superuser_can_open_tool_with_partial_token(self):
        token = UserWBToken.objects.create(
            user=self.user,
            token_name="Только аналитика",
            wb_api_token=make_wb_token(categories=["Аналитика"]),
            token_permissions=["Аналитика"],
        )

        response = self.client.get(f"/api/frontend/tools/autobidder/rules/?token_id={token.id}")

        self.assertEqual(response.status_code, 200, response.content)

    def test_regular_user_is_still_rejected_for_partial_token(self):
        user = User.objects.create_user(username="regular-token-user", password="test-password")
        UserProfile.objects.create(user=user, subscription_plan="advanced")
        Subscription.objects.create(
            user=user,
            plan="advanced",
            is_active=True,
            end_date=timezone.now() + timedelta(days=30),
        )
        token = UserWBToken.objects.create(
            user=user,
            token_name="Только аналитика",
            wb_api_token=make_wb_token(categories=["Аналитика"]),
            token_permissions=["Аналитика"],
        )
        self.client.force_authenticate(user)

        response = self.client.get(f"/api/frontend/tools/autobidder/rules/?token_id={token.id}")

        self.assertEqual(response.status_code, 403)
        message = response.json().get("detail") or response.json().get("error", "")
        self.assertIn("недостаточно прав", message)
        self.assertIn(token.token_name, message)

    @patch("glado_project.frontend_api.schedule_token_initial_sync")
    @patch("glado_project.frontend_api.resolve_wb_seller_id_from_token_value", return_value="seller-uuid")
    @patch("glado_project.frontend_api.get_all_wb_articles")
    def test_partial_token_update_preserves_articles_and_schedules_available_sync(
        self,
        articles_mock,
        _seller_id_mock,
        sync_mock,
    ):
        token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=["1001", "1002"],
            seller_id="seller-uuid",
            token_permissions=list(WB_TOKEN_CATEGORY_BITS),
        )
        partial_value = make_wb_token(
            categories=["Аналитика", "Статистика", "Продвижение"],
            read_only=True,
        )

        response = self.client.put(
            f"/api/frontend/tokens/{token.id}/",
            {"api_token_wb": partial_value, "has_jem": False},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        token.refresh_from_db()
        self.assertEqual(token.articul_numbers, ["1001", "1002"])
        self.assertEqual(token.wb_api_token, partial_value)
        self.assertTrue(response.json()["initial_sync_scheduled"])
        articles_mock.assert_not_called()
        sync_mock.assert_called_once_with(token)

    @patch("glado_project.frontend_api.schedule_token_initial_sync")
    @patch(
        "glado_project.frontend_api.resolve_wb_seller_id_from_token_value",
        side_effect=WBAPIError("unauthorized", status_code=401),
    )
    @patch(
        "glado_project.frontend_api.get_all_wb_articles",
        side_effect=WBAPIError("unauthorized", status_code=401),
    )
    def test_rejected_wb_connection_does_not_prevent_token_update(
        self,
        _articles_mock,
        _seller_id_mock,
        sync_mock,
    ):
        token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token=make_wb_token(),
            articul_numbers=["1001"],
            token_permissions=list(WB_TOKEN_CATEGORY_BITS),
        )
        replacement = make_wb_token(read_only=True)

        response = self.client.put(
            f"/api/frontend/tokens/{token.id}/",
            {"api_token_wb": replacement, "has_jem": False},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        token.refresh_from_db()
        self.assertEqual(token.wb_api_token, replacement)
        self.assertIn("отклонил авторизацию", token.last_auth_error)
        self.assertTrue(response.json()["warning"])
        sync_mock.assert_not_called()
