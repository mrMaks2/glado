import tempfile
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from api_tokens.models import UserWBToken

from .models import ProductCardMediaVersion, ProductCardSnapshot
from .services import get_product_card_history, record_product_card_snapshot, upload_product_media


class ProductCardHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="cards-history-user")
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token="test-token-value",
            articul_numbers=[123],
        )

    def test_changed_media_urls_create_a_new_snapshot(self):
        base_card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "title": "Товар",
            "photos": [{"big": "https://example.test/one.webp"}],
        }
        record_product_card_snapshot(self.user, self.token, base_card)
        record_product_card_snapshot(
            self.user,
            self.token,
            {**base_card, "photos": [{"big": "https://example.test/two.webp"}]},
        )

        self.assertEqual(ProductCardSnapshot.objects.filter(user=self.user, nm_id="123").count(), 2)
        history = get_product_card_history(self.user, self.token, 123)
        self.assertEqual(
            [snapshot["media"] for snapshot in history],
            [
                ["https://example.test/one.webp"],
                ["https://example.test/two.webp"],
            ],
        )

    def test_history_returns_one_ordered_url_per_photo(self):
        card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "photos": [
                {
                    "big": "https://example.test/first.webp",
                    "square": "https://example.test/first-square.webp",
                },
                {"c516x688": "https://example.test/second.webp"},
            ],
        }
        record_product_card_snapshot(self.user, self.token, card)

        history = get_product_card_history(self.user, self.token, 123)

        self.assertEqual(
            history[0]["media"],
            [
                "https://example.test/first.webp",
                "https://example.test/second.webp",
            ],
        )
        self.assertNotIn("Фото, шт", history[0]["parameters"])

    @patch(
        "product_cards.services.default_storage.url",
        return_value="https://storage.example.test/signed/photo.webp?signature=fresh",
    )
    def test_history_generates_renderable_url_for_archived_photo(self, storage_url_mock):
        card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "photos": [{"s3_key": "product-cards/user-1/photo.webp"}],
        }
        record_product_card_snapshot(self.user, self.token, card)

        history = get_product_card_history(self.user, self.token, 123)

        storage_url_mock.assert_called_once_with("product-cards/user-1/photo.webp")
        self.assertEqual(
            history[0]["media"],
            ["https://storage.example.test/signed/photo.webp?signature=fresh"],
        )

    @patch("product_cards.services.requests.post")
    def test_uploaded_media_is_archived_before_wb_request(self, post_mock):
        post_mock.return_value = Mock(
            status_code=200,
            content=b'{"error": false}',
            json=lambda: {"error": False},
        )
        upload = SimpleUploadedFile("photo.jpg", b"image-content", content_type="image/jpeg")

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}},
            ):
                result = upload_product_media(self.token, upload, 123, 1)

        version = ProductCardMediaVersion.objects.get(id=result["archive"]["id"])
        self.assertEqual(version.status, "uploaded")
        self.assertEqual(version.nm_id, "123")
        self.assertEqual(version.original_name, "photo.jpg")
        self.assertTrue(version.sha256)
        post_mock.assert_called_once()
