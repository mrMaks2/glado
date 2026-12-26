import django.db.models.deletion
import product_cards.models
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api_tokens", "0005_userwbtoken_initial_sync"),
        ("product_cards", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductCardMediaVersion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nm_id", models.CharField(db_index=True, max_length=32)),
                ("photo_number", models.PositiveIntegerField(default=1)),
                ("storage_key", models.CharField(editable=False, max_length=32)),
                ("file", models.FileField(max_length=500, upload_to=product_cards.models.product_card_media_upload_to)),
                ("original_name", models.CharField(blank=True, default="", max_length=255)),
                ("content_type", models.CharField(blank=True, default="", max_length=120)),
                ("size", models.PositiveBigIntegerField(default=0)),
                ("sha256", models.CharField(db_index=True, max_length=64)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("stored", "Сохранён в хранилище"),
                            ("uploaded", "Передан в Wildberries"),
                            ("failed", "Ошибка Wildberries"),
                        ],
                        db_index=True,
                        default="stored",
                        max_length=16,
                    ),
                ),
                ("wb_response", models.JSONField(blank=True, default=dict)),
                ("error", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "token",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="product_card_media_versions",
                        to="api_tokens.userwbtoken",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="product_card_media_versions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="productcardmediaversion",
            index=models.Index(
                fields=["user", "token", "nm_id", "-created_at"],
                name="pc_media_user_token_nm",
            ),
        ),
        migrations.AddIndex(
            model_name="productcardmediaversion",
            index=models.Index(
                fields=["nm_id", "status", "created_at"],
                name="pc_media_nm_status",
            ),
        ),
    ]
