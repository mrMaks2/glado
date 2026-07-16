from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q


AB_TEST_ACTIVE_STATUSES = (
    "validation",
    "scheduled",
    "uploading_image",
    "waiting_for_publication",
    "transition_buffer",
    "taking_start_snapshot",
    "running",
    "taking_end_snapshot",
    "switching_variant",
    "paused",
)


def ab_test_variant_upload_to(instance, filename):
    suffix = Path(filename or "").suffix.lower()[:12]
    return f"ab-tests/user-{instance.test.user_id}/test-{instance.test_id}/{uuid4().hex}{suffix}"


class ABTest(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_VALIDATION = "validation"
    STATUS_SCHEDULED = "scheduled"
    STATUS_UPLOADING = "uploading_image"
    STATUS_WAITING = "waiting_for_publication"
    STATUS_BUFFER = "transition_buffer"
    STATUS_START_SNAPSHOT = "taking_start_snapshot"
    STATUS_RUNNING = "running"
    STATUS_END_SNAPSHOT = "taking_end_snapshot"
    STATUS_SWITCHING = "switching_variant"
    STATUS_PAUSED = "paused"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_DRAFT, "Черновик"),
        (STATUS_VALIDATION, "Проверка"),
        (STATUS_SCHEDULED, "Запланирован"),
        (STATUS_UPLOADING, "Загрузка изображения"),
        (STATUS_WAITING, "Ожидание публикации"),
        (STATUS_BUFFER, "Переходный буфер"),
        (STATUS_START_SNAPSHOT, "Начальный снимок"),
        (STATUS_RUNNING, "Идёт тестирование"),
        (STATUS_END_SNAPSHOT, "Конечный снимок"),
        (STATUS_SWITCHING, "Переключение варианта"),
        (STATUS_PAUSED, "Приостановлен"),
        (STATUS_COMPLETED, "Завершён"),
        (STATUS_FAILED, "Ошибка"),
        (STATUS_CANCELLED, "Отменён"),
    ]

    ACTIVE_STATUSES = AB_TEST_ACTIVE_STATUSES

    ROTATION_CHOICES = [
        ("sequential", "По порядку"),
        ("balanced", "Сбалансированно"),
    ]
    FINAL_ACTION_CHOICES = [
        ("winner", "Установить победителя"),
        ("original", "Вернуть исходное изображение"),
        ("last", "Оставить последний вариант"),
        ("manual", "Не менять до ручного решения"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ab_tests")
    token = models.ForeignKey(
        "api_tokens.UserWBToken",
        on_delete=models.PROTECT,
        related_name="ab_image_tests",
    )
    name = models.CharField(max_length=160)
    nm_id = models.CharField(max_length=32, db_index=True)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    interval_minutes = models.PositiveIntegerField(default=30)
    transition_minutes = models.PositiveIntegerField(default=5)
    rotation_mode = models.CharField(max_length=24, choices=ROTATION_CHOICES, default="sequential")
    campaign_ids = models.JSONField(default=list)
    original_media = models.JSONField(default=list)
    settings = models.JSONField(default=dict)
    runtime = models.JSONField(default=dict)
    current_variant = models.ForeignKey(
        "ABTestVariant",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    current_cycle = models.PositiveIntegerField(default=1)
    current_interval_number = models.PositiveIntegerField(default=0)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)
    next_action_at = models.DateTimeField(null=True, blank=True, db_index=True)
    state_changed_at = models.DateTimeField(auto_now_add=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    final_action = models.CharField(max_length=24, choices=FINAL_ACTION_CHOICES, default="manual")
    final_summary = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "nm_id"],
                condition=Q(status__in=AB_TEST_ACTIVE_STATUSES),
                name="unique_active_ab_test_per_user_nm",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "next_action_at"]),
            models.Index(fields=["user", "archived_at", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.name} · {self.nm_id}"


class ABTestVariant(models.Model):
    STATUS_CHOICES = [
        ("active", "Активен"),
        ("excluded", "Исключён"),
        ("winner", "Победитель"),
    ]

    test = models.ForeignKey(ABTest, on_delete=models.CASCADE, related_name="variants")
    name = models.CharField(max_length=120)
    source_file = models.FileField(upload_to=ab_test_variant_upload_to, max_length=500, blank=True)
    source_url = models.URLField(max_length=2000, blank=True, default="")
    original_filename = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=120, blank=True)
    file_size = models.PositiveBigIntegerField(default=0)
    source_hash = models.CharField(max_length=64, blank=True)
    published_url = models.URLField(max_length=2000, blank=True)
    position = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="active")
    total_views = models.BigIntegerField(default=0)
    total_clicks = models.BigIntegerField(default=0)
    total_atbs = models.BigIntegerField(default=0)
    total_orders = models.BigIntegerField(default=0)
    total_cost = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))
    total_exposure_seconds = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["test", "position"], name="unique_ab_variant_position"),
        ]

    def __str__(self):
        return f"{self.test_id}: {self.name}"


class ABStatSnapshot(models.Model):
    test = models.ForeignKey(ABTest, on_delete=models.CASCADE, related_name="snapshots")
    captured_at = models.DateTimeField(db_index=True)
    business_date = models.DateField(db_index=True)
    views = models.BigIntegerField(default=0)
    clicks = models.BigIntegerField(default=0)
    atbs = models.BigIntegerField(default=0)
    orders = models.BigIntegerField(default=0)
    cost = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))
    raw_response = models.JSONField(default=list)

    class Meta:
        ordering = ["captured_at"]
        indexes = [models.Index(fields=["test", "business_date", "captured_at"])]


class ABTestInterval(models.Model):
    STATUS_CHOICES = [
        ("pending", "В процессе"),
        ("valid", "Валиден"),
        ("no_activity", "Нет активности"),
        ("invalid", "Невалиден"),
        ("excluded", "Исключён"),
    ]

    test = models.ForeignKey(ABTest, on_delete=models.CASCADE, related_name="intervals")
    variant = models.ForeignKey(ABTestVariant, on_delete=models.CASCADE, related_name="intervals")
    cycle_number = models.PositiveIntegerField(default=1)
    sequence_number = models.PositiveIntegerField(default=1)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    actual_duration_seconds = models.PositiveIntegerField(default=0)
    start_snapshot = models.ForeignKey(
        ABStatSnapshot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="started_intervals",
    )
    end_snapshot = models.ForeignKey(
        ABStatSnapshot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ended_intervals",
    )
    views_delta = models.BigIntegerField(default=0)
    clicks_delta = models.BigIntegerField(default=0)
    atbs_delta = models.BigIntegerField(default=0)
    orders_delta = models.BigIntegerField(default=0)
    cost_delta = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="pending", db_index=True)
    is_valid = models.BooleanField(default=False)
    included_in_totals = models.BooleanField(default=True)
    is_extended = models.BooleanField(default=False)
    invalid_reason = models.CharField(max_length=255, blank=True)
    retries = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sequence_number", "id"]
        indexes = [
            models.Index(fields=["test", "status", "started_at"]),
            models.Index(fields=["variant", "cycle_number"]),
        ]


class ABTestLog(models.Model):
    LEVEL_CHOICES = [
        ("info", "Информация"),
        ("warning", "Предупреждение"),
        ("error", "Ошибка"),
    ]

    test = models.ForeignKey(ABTest, on_delete=models.CASCADE, related_name="logs")
    level = models.CharField(max_length=16, choices=LEVEL_CHOICES, default="info")
    action = models.CharField(max_length=80, db_index=True)
    message = models.TextField()
    method = models.CharField(max_length=12, blank=True)
    endpoint = models.CharField(max_length=500, blank=True)
    request_time = models.DateTimeField(null=True, blank=True)
    response_time = models.DateTimeField(null=True, blank=True)
    http_status = models.PositiveIntegerField(null=True, blank=True)
    attempt = models.PositiveIntegerField(default=1)
    error = models.TextField(blank=True)
    response_hash = models.CharField(max_length=64, blank=True)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["test", "-created_at"])]
