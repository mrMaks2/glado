import base64
import json
from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase

from common.wb_api import WB_TOKEN_CATEGORY_BITS, inspect_wb_token_permissions, validate_glado_wb_token
from glado_project.frontend_api import build_article_suggestions, get_all_wb_articles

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


class InitialTokenDataTests(TestCase):
    @patch("glado_project.frontend_api.wb_request")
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
