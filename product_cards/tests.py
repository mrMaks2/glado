import tempfile
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from api_tokens.models import UserWBToken

from .models import ProductCardMediaVersion, ProductCardSnapshot
from .services import record_product_card_snapshot, upload_product_media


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
