import io
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from .services import (
    ABTestError,
    aggregate_stats,
    build_variant_gallery,
    ensure_public_image_url,
    hash_distance,
    inspect_uploaded_image,
    normalize_variants,
    percentage,
)


def image_upload(name, size=(700, 900), color="white"):
    buffer = io.BytesIO()
    Image.new("RGB", size, color=color).save(buffer, format="JPEG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/jpeg")


class ABTestServicesTests(SimpleTestCase):
    def test_aggregate_stats_filters_by_date_and_nm_id(self):
        payload = [
            {
                "advertId": 10,
                "days": [
                    {
                        "date": "2026-07-16T00:00:00Z",
                        "apps": [
                            {
                                "appType": 1,
                                "nms": [
                                    {"nmId": 123, "views": 100, "clicks": 10, "atbs": 3, "orders": 1, "sum": 25.5},
                                    {"nmId": 999, "views": 900, "clicks": 90, "atbs": 30, "orders": 10, "sum": 250},
                                ],
                            },
                            {
                                "appType": 32,
                                "nms": [
                                    {"nmId": 123, "views": 50, "clicks": 5, "atbs": 2, "orders": 1, "sum": 14.25},
                                ],
                            },
                        ],
                    },
                    {
                        "date": "2026-07-15",
                        "apps": [{"nms": [{"nmId": 123, "views": 1000, "clicks": 100, "atbs": 50, "orders": 20, "sum": 500}]}],
                    },
                ],
            }
        ]

        result = aggregate_stats(payload, "123", date(2026, 7, 16))

        self.assertEqual(result["views"], 150)
        self.assertEqual(result["clicks"], 15)
        self.assertEqual(result["atbs"], 5)
        self.assertEqual(result["orders"], 2)
        self.assertEqual(result["cost"], Decimal("39.75"))

    def test_gallery_keeps_original_tail_and_removes_duplicate(self):
        test = SimpleNamespace(
            original_media=[
                "https://cdn.example/original-main.webp",
                "https://cdn.example/second.webp",
                "https://cdn.example/test.webp?size=big",
            ]
        )
        variant = SimpleNamespace(source_url="https://cdn.example/test.webp")

        gallery = build_variant_gallery(test, variant)

        self.assertEqual(
            gallery,
            [
                "https://cdn.example/test.webp",
                "https://cdn.example/second.webp",
            ],
        )

    def test_metrics_and_hash_distance(self):
        self.assertEqual(percentage(5, 100), 5.0)
        self.assertIsNone(percentage(1, 0))
        self.assertEqual(hash_distance("0000000000000000", "0000000000000003"), 2)

    def test_private_image_url_is_rejected(self):
        with self.assertRaises(ABTestError):
            ensure_public_image_url("http://127.0.0.1/internal.png")

    def test_uploaded_image_is_validated_and_rewound(self):
        uploaded = image_upload("variant-a.jpg")

        result = inspect_uploaded_image(uploaded)

        self.assertEqual(result["width"], 700)
        self.assertEqual(result["height"], 900)
        self.assertEqual(result["format"], "JPEG")
        self.assertEqual(uploaded.tell(), 0)

    def test_variants_are_built_from_uploaded_files(self):
        variants = normalize_variants(
            [{"name": "A"}, {"name": "B"}],
            [
                image_upload("a.jpg", color="white"),
                image_upload("b.jpg", color="black"),
            ],
        )

        self.assertEqual([item["name"] for item in variants], ["A", "B"])
        self.assertTrue(all(item["source_file"] for item in variants))
