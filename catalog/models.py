from django.db import models


class MarketplaceCabinet(models.Model):
    STATUS_CHOICES = [
        ("pending", "Ожидает синхронизации"),
        ("ready", "Готов"),
        ("syncing", "Синхронизация"),
        ("error", "Ошибка"),
        ("disabled", "Отключён"),
    ]

    workspace = models.ForeignKey("workspaces.Workspace", on_delete=models.CASCADE, related_name="cabinets")
    token = models.OneToOneField("api_tokens.UserWBToken", on_delete=models.CASCADE, related_name="cabinet")
    name = models.CharField(max_length=180)
    seller_id = models.CharField(max_length=100, blank=True, default="", db_index=True)
    marketplace = models.CharField(max_length=32, default="wildberries")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending", db_index=True)
    permissions = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "is_active"])]


class Product(models.Model):
    marketplace = models.CharField(max_length=32, default="wildberries")
    external_id = models.CharField(max_length=100)
    title = models.CharField(max_length=500, blank=True, default="")
    brand = models.CharField(max_length=255, blank=True, default="")
    category = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["marketplace", "external_id"], name="unique_marketplace_product"),
        ]
        indexes = [models.Index(fields=["external_id"])]


class CabinetProduct(models.Model):
    cabinet = models.ForeignKey(MarketplaceCabinet, on_delete=models.CASCADE, related_name="cabinet_products")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="cabinet_products")
    vendor_code = models.CharField(max_length=100, blank=True, default="", db_index=True)
    is_active = models.BooleanField(default=True)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["cabinet", "product"], name="unique_product_per_cabinet"),
        ]
        indexes = [models.Index(fields=["cabinet", "is_active"])]


class ProductVariant(models.Model):
    cabinet_product = models.ForeignKey(CabinetProduct, on_delete=models.CASCADE, related_name="variants")
    external_id = models.CharField(max_length=100)
    size = models.CharField(max_length=100, blank=True, default="")
    barcode = models.CharField(max_length=100, blank=True, default="", db_index=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["cabinet_product", "external_id"], name="unique_product_variant"),
        ]


class ProductSnapshot(models.Model):
    QUALITY_CHOICES = [
        ("actual", "Фактические данные"),
        ("estimated", "Расчётные данные"),
        ("missing", "Нет данных"),
        ("syncing", "Обновляется"),
        ("error", "Ошибка источника"),
    ]

    cabinet_product = models.ForeignKey(CabinetProduct, on_delete=models.CASCADE, related_name="snapshots")
    captured_at = models.DateTimeField(db_index=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    sale_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    stock = models.IntegerField(null=True, blank=True)
    orders = models.IntegerField(null=True, blank=True)
    revenue = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    ad_spend = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    data_quality = models.CharField(max_length=16, choices=QUALITY_CHOICES, default="actual")
    source_error = models.CharField(max_length=255, blank=True, default="")
    metrics = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-captured_at"]
        indexes = [models.Index(fields=["cabinet_product", "captured_at"])]


class SyncState(models.Model):
    STATUS_CHOICES = [
        ("pending", "Ожидает"),
        ("syncing", "Обновляется"),
        ("success", "Готово"),
        ("partial", "Частично"),
        ("error", "Ошибка"),
    ]

    cabinet = models.ForeignKey(MarketplaceCabinet, on_delete=models.CASCADE, related_name="sync_states")
    entity_type = models.CharField(max_length=80)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending")
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=100, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
    retryable = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["cabinet", "entity_type"], name="unique_cabinet_sync_state"),
        ]

