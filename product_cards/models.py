from django.conf import settings
from django.db import models

from api_tokens.models import UserWBToken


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
