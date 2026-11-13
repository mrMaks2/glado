from django.conf import settings
from django.db import models

from api_tokens.models import UserWBToken


def product_card_media_upload_to(instance, filename):
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    media_type = getattr(instance, "media_type", "photo") or "photo"
    return (
        f"product-cards/user-{instance.user_id}/token-{instance.token_id or 'deleted'}/"
        f"nm-{instance.nm_id}/{media_type}/{instance.storage_key}.{extension}"
    )


class ProductCardSnapshot(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="product_card_snapshots",
    )
    token = models.ForeignKey(
        UserWBToken,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="product_card_snapshots",
    )
    nm_id = models.CharField(max_length=32, db_index=True)
    vendor_code = models.CharField(max_length=255, blank=True, default="")
    captured_at = models.DateTimeField(auto_now_add=True, db_index=True)
    fingerprint = models.CharField(max_length=64, db_index=True)
    parameters = models.JSONField(default=dict)
    data = models.JSONField(default=dict)

    class Meta:
        ordering = ["-captured_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "token", "nm_id", "fingerprint"],
                name="unique_product_card_snapshot_state",
            )
        ]
        indexes = [
            models.Index(fields=["user", "token", "nm_id", "-captured_at"], name="product_car_user_id_a031f3_idx"),
            models.Index(fields=["nm_id", "captured_at"], name="product_car_nm_id_2c0392_idx"),
        ]

    def __str__(self):
        return f"{self.nm_id} @ {self.captured_at:%Y-%m-%d %H:%M}"


class ProductCardMediaVersion(models.Model):
    MEDIA_TYPE_CHOICES = [
        ("photo", "Фотография"),
        ("video", "Видео"),
    ]
    STATUS_CHOICES = [
        ("stored", "Сохранён в хранилище"),
        ("uploaded", "Передан в Wildberries"),
        ("failed", "Ошибка Wildberries"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="product_card_media_versions",
    )
    token = models.ForeignKey(
        UserWBToken,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="product_card_media_versions",
    )
    nm_id = models.CharField(max_length=32, db_index=True)
    media_type = models.CharField(
        max_length=16,
        choices=MEDIA_TYPE_CHOICES,
        default="photo",
        db_index=True,
    )
    photo_number = models.PositiveIntegerField(default=1)
    storage_key = models.CharField(max_length=32, editable=False)
    file = models.FileField(upload_to=product_card_media_upload_to, max_length=500)
    original_name = models.CharField(max_length=255, blank=True, default="")
    content_type = models.CharField(max_length=120, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, db_index=True)
    source_url = models.CharField(max_length=2048, blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="stored", db_index=True)
    wb_response = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "token", "nm_id", "-created_at"], name="pc_media_user_token_nm"),
            models.Index(fields=["nm_id", "status", "created_at"], name="pc_media_nm_status"),
        ]

    def __str__(self):
        return f"{self.nm_id} {self.media_type} #{self.photo_number} @ {self.created_at:%Y-%m-%d %H:%M}"
