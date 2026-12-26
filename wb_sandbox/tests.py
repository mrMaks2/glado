import base64
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve

from common.wb_api import WBAPIError, validate_glado_wb_token, wb_request, wb_token_access_profile
from common.wb_transport import wb_transport_url
from .client import ENDPOINTS, SandboxClient, SandboxError
from .seed import BRAND, SAMPLES, populate
from .services import require_sandbox


def credential(**overrides):
    payload = {"acc": 2, "t": True, "exp": int(time.time()) + 600, "sid": "sandbox", **overrides}
    return "test." + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=") + ".fixture"


class SandboxIsolationTests(SimpleTestCase):
    @patch("requests.Session.request")
    def test_order_and_warehouse_paths_reject_other_resources(self, request):
        client = SandboxClient(credential())
        for operation, key in (("receive", "../5"), ("stock", "9?x=1"), ("decline", "01"),
                               ("dispatch", "WB-GI-9"), ("close", "WB-GI-SAND-1/extra")):
            with self.assertRaises(SandboxError):
                client.call(operation, key=key)
        request.assert_not_called()

    def test_resume_never_reissues_an_unconfirmed_order_batch(self):
        from .scenarios import Exercises
        exercise = Exercises.__new__(Exercises)
        exercise.state = {"warehouse": 1, "articles": [11, 12, 13], "previous": [], "requested": True}
        exercise.stock = Mock(return_value=["a", "b", "c"])
        exercise.call = Mock(return_value={"orders": []})
        with self.assertRaises(SandboxError):
            exercise.orders()
        exercise.call.assert_called_once_with("new_orders")

    def test_only_sandbox_hosts(self):
        for method, url in ENDPOINTS.values():
            parts = urlsplit(url)
            self.assertEqual(parts.scheme, "https")
            self.assertIn(parts.netloc, {
                "content-api-sandbox.wildberries.ru", "discounts-prices-api-sandbox.wildberries.ru",
                "feedbacks-api-sandbox.wildberries.ru", "marketplace-api-sandbox.wildberries.ru",
                "advert-api-sandbox.wildberries.ru",
            })

    def test_wrong_credentials_rejected_before_io(self):
        with patch("requests.Session.request") as request:
            for value in (None, "bad", credential(acc=1), credential(t=False),
                          credential(iss="glado-wb-simulator"), credential(exp=1)):
                with self.assertRaises(SandboxError):
                    SandboxClient(value).call("prices")
            request.assert_not_called()

    @override_settings(WB_OFFICIAL_SANDBOX=False)
    @patch.dict(os.environ, WB_SIMULATOR_URL="")
    def test_no_test_access_in_regular_mode(self):
        value = credential()
        with self.assertRaises(ValidationError):
            validate_glado_wb_token(value, require_full_access=False)
        with self.assertRaises(SandboxError):
            require_sandbox()
        obj = SimpleNamespace(token_type="test", wb_api_token=value, token_permissions=["Контент"])
        self.assertNotIn("product_cards", wb_token_access_profile(obj)["capabilities"])

    @override_settings(WB_OFFICIAL_SANDBOX=True)
    @patch.dict(os.environ, DJANGO_SETTINGS_MODULE="wb_sandbox.settings")
    @patch("requests.Session.request")
    def test_existing_tools_only_get_supported_reads(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = {"cards": []}
        value = credential()
        url = "https://content-api.wildberries.ru/content/v2/get/cards/list"
        self.assertEqual(wb_request("POST", url, value, json={}), {"cards": []})
        self.assertEqual(request.call_args.args, ENDPOINTS["cards"])
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        for target in (url + "?override=1", "https://discounts-prices-api.wildberries.ru/api/v2/upload/task",
                       "https://feedbacks-api.wildberries.ru/api/v1/feedbacks/answer"):
            with self.assertRaises(WBAPIError):
                wb_request("POST", target, value, json={})
        with self.assertRaises(ValueError):
            wb_transport_url(url, value)
        request.assert_called_once()

    @patch("wb_sandbox.client._pace")
    @patch("requests.Session.request")
    def test_write_never_retried_or_redirected(self, request, pace):
        for status in (302, 429, 500):
            request.reset_mock()
            request.return_value.status_code = status
            with self.assertRaises(SandboxError):
                SandboxClient(credential()).call("create", body=[])
            request.assert_called_once()
            self.assertIs(request.call_args.kwargs["allow_redirects"], False)

    def test_only_preview_and_sandbox_routes(self):
        for page in ("tokens/", "payments/", "product-cards/update/", "auth/register/", "tools/repricer/rollback/1/"):
            with self.assertRaises(Resolver404):
                resolve("/api/frontend/" + page, urlconf="wb_sandbox.urls")
        with self.assertRaises(Resolver404):
            resolve("/api/frontend/sandbox/", urlconf="glado_project.urls")

    def test_apply_and_scheduling_blocked(self):
        from .api import PreviewOnly
        for path, data in [("feedback_run", {"dry_run": False}), ("repricer_run", {"dry_run": "true"}),
                           ("repricer_rules", {"is_enabled": True}), ("feedback_rules", {"is_enabled": 1})]:
            req = SimpleNamespace(method="POST", content_type="application/json", data=data,
                                  resolver_match=SimpleNamespace(url_name=path))
            self.assertEqual(PreviewOnly(None).process_view(req, None, [], {}).status_code, 403)


class SandboxSeedTests(SimpleTestCase):
    def setUp(self):
        self.items = [{"vendorCode": s.code, "brand": BRAND, "title": s.title, "nmID": i}
                      for i, s in enumerate(SAMPLES, 1)]
        self.prices = [{"nmID": i, "discount": s.discount,
                        "sizes": [{"price": s.price, "discountedPrice": s.price * (100 - s.discount) / 100}]}
                       for i, s in enumerate(SAMPLES, 1)]
        self.notes = [{"productDetails": {"nmId": i}, "text": text, "productValuation": 5}
                      for i, s in enumerate(SAMPLES, 1) for text in s.reviews]
        self.client_mock = Mock()
        self.client_mock.call.side_effect = self.respond
        self.writes = []

    def respond(self, operation, *, params=None, body=None):
        if operation == "cards":
            return {"cards": self.items}
        if operation == "prices":
            return {"data": {"listGoods": self.prices}}
        if operation == "reviews":
            return {"data": {"feedbacks": self.notes if params["isAnswered"] == "false" else []}}
        self.writes.append((operation, body))
        if operation == "make_reviews":
            self.notes.append({"productDetails": {"nmId": 1}, "text": SAMPLES[0].reviews[0]})
        return {}

    def test_repeat_preserves_custom_prices_and_no_duplicates(self):
        self.prices[0]["sizes"][0].update(price=700, discountedPrice=630)
        result = populate(self.client_mock)
        self.assertEqual(result[0]["final"], 630)
        self.assertEqual(sum(len(item["reviews"]) for item in result), 6)
        self.assertEqual(self.writes, [])

    def test_only_missing_feedback_restored(self):
        self.notes.pop(0)
        populate(self.client_mock)
        self.assertEqual(self.writes, [("make_reviews", {"feedbacks": [
            {"nmId": 1, "texts": [SAMPLES[0].reviews[0]]}
        ]})])

    def test_foreign_card_prevents_writes(self):
        self.items[0]["brand"] = "Другой бренд"
        with self.assertRaises(SandboxError):
            populate(self.client_mock)
        self.assertEqual(self.writes, [])

    def test_failed_inventory_read_prevents_writes(self):
        self.client_mock.call.side_effect = lambda *a, **k: {}
        with self.assertRaises(SandboxError):
            populate(self.client_mock)
        self.assertEqual(self.writes, [])


@override_settings(SETTINGS_MODULE="wb_sandbox.settings", WB_OFFICIAL_SANDBOX=True, ROOT_URLCONF="wb_sandbox.urls")
class SandboxWorkspaceTests(TestCase):
    @patch("wb_sandbox.services.get_all_wb_articles")
    @patch("wb_sandbox.services.populate")
    def test_seed_connects_catalog_and_keeps_user_rules(self, seed, catalog):
        from django.db import connection
        from rest_framework.test import APIClient

        from api_tokens.models import UserWBToken
        from catalog.models import CabinetProduct
        from price_tools.models import RepricerRule
        from .services import local_account, synchronize

        user, password = local_account()
        value = credential()
        seed.return_value = [{"article": 12, "final": 540}]
        catalog.return_value = ([12], [{"external_id": "12", "title": "Учебный блокнот", "vendor_code": "GLADO-12"}])
        synchronize(user, credential=value, seed=True)
        token = UserWBToken.objects.get(user=user)
        self.assertEqual(token.wb_api_token, value)
        with connection.cursor() as cursor:
            cursor.execute("SELECT wb_api_token FROM api_tokens_userwbtoken WHERE id=%s", [token.pk])
            self.assertNotEqual(cursor.fetchone()[0], value)
        self.assertEqual(CabinetProduct.objects.get(cabinet__token=token).product.external_id, "12")
        rule = RepricerRule.objects.get(token=token)
        self.assertFalse(rule.is_enabled)
        target = rule.article_rules.get(article_id="12")
        self.assertTrue(target.is_enabled)
        self.assertEqual(target.min_price, 560)
        target.min_price = 567
        target.save()
        self.assertTrue(local_account()[0].check_password(password))
        client = APIClient()
        path = "/api/frontend/sandbox/"
        self.assertEqual(client.post(path, {"action": "seed"}, format="json").status_code, 401)
        client.force_authenticate(user=user)
        for action in ("price", "reply", "orders"):
            self.assertEqual(client.post(path, {"action": action}, format="json").status_code, 400)
        response = client.post(path, {"action": "seed"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(value, response.content.decode())
        target.refresh_from_db()
        self.assertEqual(target.min_price, 567)
        self.assertEqual(UserWBToken.objects.count(), 1)
        self.assertEqual(CabinetProduct.objects.count(), 1)
