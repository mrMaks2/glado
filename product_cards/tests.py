import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from api_tokens.models import UserWBToken

from .models import ProductCardMediaVersion, ProductCardSnapshot
from .services import get_product_card_history, record_product_card_snapshot, upload_product_media


class ProductCardHistoryTests(TestCase):
    def setUp(self):
        # Media transport is mocked in this class. Production Basic quotas now
        # have a 30-minute interval; transport tests must not share live slots.
        # These tests inspect files and archive records behind mocked HTTP.
        # Keep the isolated simulator active and its production guards intact.
        self.enterContext(patch("product_cards.services.wb_download_url", side_effect=lambda url: url))
        self.enterContext(patch("product_cards.services.wb_transport_url", side_effect=lambda url, value: url))
        limiter = patch('product_cards.services.acquire_wb_api_slot')
        limiter.start()
        self.addCleanup(limiter.stop)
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

    @override_settings(
        AWS_STORAGE_BUCKET_NAME="glado-stage-media",
        AWS_S3_ENDPOINT_URL="https://storage.yandexcloud.net",
    )
    @patch(
        "product_cards.services.default_storage.url",
        return_value="https://storage.example.test/signed/photo.png?signature=fresh",
    )
    def test_history_refreshes_legacy_expired_s3_photo_url(self, storage_url_mock):
        card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "photos": [
                {
                    "big": (
                        "https://storage.yandexcloud.net/glado-stage-media/"
                        "product-cards/user-1/token-2/nm-123/old.png"
                        "?X-Amz-Date=20260717T084000Z&X-Amz-Expires=3600"
                    )
                }
            ],
        }
        record_product_card_snapshot(self.user, self.token, card)

        history = get_product_card_history(self.user, self.token, 123)

        storage_url_mock.assert_called_once_with("product-cards/user-1/token-2/nm-123/old.png")
        self.assertEqual(
            history[0]["media"],
            ["https://storage.example.test/signed/photo.png?signature=fresh"],
        )

    @patch("product_cards.services._archive_remote_product_video")
    def test_changed_video_urls_create_snapshots_and_history(self, archive_video_mock):
        archive_video_mock.side_effect = lambda token, nm_id, url: SimpleNamespace(
            file=SimpleNamespace(name=f"product-cards/video/{url.rsplit('/', 1)[-1]}")
        )
        base_card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "video": "https://example.test/old.mp4",
        }
        record_product_card_snapshot(self.user, self.token, base_card)
        record_product_card_snapshot(
            self.user,
            self.token,
            {**base_card, "video": "https://example.test/new.mp4"},
        )

        history = get_product_card_history(self.user, self.token, 123)

        self.assertEqual(ProductCardSnapshot.objects.filter(user=self.user, nm_id="123").count(), 2)
        self.assertEqual(
            [snapshot["video_identity"] for snapshot in history],
            ["https://example.test/old.mp4", "https://example.test/new.mp4"],
        )
        self.assertNotIn("Видео", history[0]["parameters"])

    @patch(
        "product_cards.services.default_storage.url",
        return_value="https://storage.example.test/signed/video.mp4?signature=fresh",
    )
    def test_history_generates_renderable_url_for_archived_video(self, storage_url_mock):
        card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "video": "https://wb.example.test/video.mp4",
            "video_s3_key": "product-cards/user-1/video/archive.mp4",
        }
        record_product_card_snapshot(self.user, self.token, card)

        history = get_product_card_history(self.user, self.token, 123)

        storage_url_mock.assert_called_once_with(
            "product-cards/user-1/video/archive.mp4",
            parameters={
                "ResponseContentType": "video/mp4",
                "ResponseContentDisposition": "inline",
            },
        )
        self.assertEqual(history[0]["video"], "https://storage.example.test/signed/video.mp4?signature=fresh")
        self.assertEqual(history[0]["video_identity"], "https://wb.example.test/video.mp4")

    @patch(
        "product_cards.services.default_storage.url",
        return_value="https://storage.example.test/signed/legacy-video.mp4?signature=fresh",
    )
    def test_history_recovers_legacy_video_from_archived_version(self, storage_url_mock):
        source_url = "https://wb.example.test/legacy-video.mp4"
        ProductCardSnapshot.objects.create(
            user=self.user,
            token=self.token,
            nm_id="123",
            vendor_code="vendor",
            fingerprint="legacy-video-fingerprint",
            parameters={},
            data={
                "nmID": 123,
                "vendorCode": "vendor",
                "video": source_url,
            },
        )
        ProductCardMediaVersion.objects.create(
            user=self.user,
            token=self.token,
            nm_id="123",
            media_type="video",
            photo_number=1,
            storage_key="legacyvideo",
            file="product-cards/user-1/token-1/nm-123/video/legacy.mp4",
            original_name="legacy.mp4",
            content_type="video/mp4",
            size=100,
            sha256="legacy-video-sha256",
            source_url=source_url,
            status="stored",
        )

        history = get_product_card_history(self.user, self.token, 123)

        storage_url_mock.assert_called_once_with(
            "product-cards/user-1/token-1/nm-123/video/legacy.mp4",
            parameters={
                "ResponseContentType": "video/mp4",
                "ResponseContentDisposition": "inline",
            },
        )
        self.assertEqual(
            history[0]["video"],
            "https://storage.example.test/signed/legacy-video.mp4?signature=fresh",
        )
        self.assertEqual(history[0]["video_identity"], source_url)

    @patch("product_cards.services.requests.get")
    def test_remote_product_video_is_archived_with_snapshot(self, get_mock):
        response = Mock()
        response.headers = {"Content-Type": "video/mp4", "Content-Length": "13"}
        response.iter_content.return_value = [b"video-content"]
        get_mock.return_value = response
        card = {
            "nmID": 123,
            "vendorCode": "vendor",
            "video": "https://wb.example.test/video.mp4",
        }

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}},
            ):
                snapshot = record_product_card_snapshot(self.user, self.token, card)

        version = ProductCardMediaVersion.objects.get(media_type="video", source_url=card["video"])
        self.assertEqual(snapshot.data["video_s3_key"], version.file.name)
        self.assertEqual(version.size, len(b"video-content"))
        self.assertEqual(version.status, "stored")
        from common.wb_transport import simulator_url
        get_mock.assert_called_once_with(card["video"], stream=True, timeout=(10, 60),
                                         **({"allow_redirects": False} if simulator_url() else {}))
        response.close.assert_called_once()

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

    @patch("product_cards.services.requests.post")
    def test_uploaded_video_uses_video_rules_and_is_archived(self, post_mock):
        post_mock.return_value = Mock(
            status_code=200,
            content=b'{"error": false}',
            json=lambda: {"error": False},
        )
        upload = SimpleUploadedFile("video.mp4", b"video-content", content_type="video/mp4")

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}},
            ):
                result = upload_product_media(self.token, upload, 123, 12)

        version = ProductCardMediaVersion.objects.get(id=result["archive"]["id"])
        self.assertEqual(version.media_type, "video")
        self.assertEqual(version.photo_number, 1)
        self.assertEqual(result["archive"]["media_type"], "video")
        self.assertEqual(post_mock.call_args.kwargs["headers"]["X-Photo-Number"], "1")

    @patch("product_cards.services.requests.post")
    @patch("product_cards.services.is_demo_token", return_value=True)
    def test_demo_video_is_archived_without_wb_request(self, is_demo_mock, post_mock):
        upload = SimpleUploadedFile("demo.mp4", b"demo-video", content_type="video/mp4")

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}},
            ):
                result = upload_product_media(self.token, upload, 123, 1)

        version = ProductCardMediaVersion.objects.get(id=result["archive"]["id"])
        self.assertEqual(version.media_type, "video")
        self.assertEqual(version.wb_response, {"demo": True, "wb_called": False})
        is_demo_mock.assert_called_once_with(self.token)
        post_mock.assert_not_called()
