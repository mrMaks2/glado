import base64
import json
from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework.test import APIClient

from common.wb_api import (
    WB_TOKEN_CATEGORY_BITS,
    inspect_wb_token_permissions,
    resolve_wb_seller_id,
    resolve_wb_seller_id_from_token_value,
    validate_glado_wb_token,
)
from glado_project.frontend_api import build_article_suggestions, get_all_wb_articles, get_base_options

from .models import UserWBToken
from .services import schedule_token_initial_sync


def make_wb_token(*, categories=None, read_only=False, acc=3):
    scope = 0
    for category in categories or WB_TOKEN_CATEGORY_BITS:
        scope |= 1 << WB_TOKEN_CATEGORY_BITS[category]
    if read_only:
        scope |= 1 << 30
    payload = {
        "acc": acc,
        "for": "self",
        "t": False,
        "s": scope,
        "exp": int((datetime.now() + timedelta(days=30)).timestamp()),
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


class WBTokenPermissionTests(TestCase):
    def test_full_personal_token_is_accepted(self):
        info = validate_glado_wb_token(make_wb_token())

        self.assertFalse(info["read_only"])
        self.assertEqual(info["missing_categories"], [])

    def test_read_only_token_is_rejected(self):
        with self.assertRaisesMessage(ValidationError, "Read Only"):
            validate_glado_wb_token(make_wb_token(read_only=True))

    def test_missing_categories_are_reported(self):
        token = make_wb_token(categories=["Контент", "Аналитика"])

        info = inspect_wb_token_permissions(token)

        self.assertIn("Цены и скидки", info["missing_categories"])
        with self.assertRaisesMessage(ValidationError, "отсутствуют категории"):
            validate_glado_wb_token(token)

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
