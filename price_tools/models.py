from decimal import Decimal

from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class RepricerRule(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="repricer_rules")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="repricer_rules")
    name = models.CharField(max_length=120, default="Репрайсер WB")
    is_enabled = models.BooleanField(default=False)
    storefront_id = models.CharField(max_length=30, blank=True, default="")
    market_interval = models.PositiveSmallIntegerField(default=0)
    market_last_check_at = models.DateTimeField(null=True, blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "token", "name")
        indexes = [
            models.Index(fields=["user", "token", "is_enabled"]),
            models.Index(fields=["last_run_at"]),
        ]

    def __str__(self):
        return f"{self.name}: {self.token}"


class RepricerArticleRule(models.Model):
    STRATEGY_CHOICES = [
        ("corridor", "Коридор цен"),
        ("target_margin", "Целевая маржа"),
        ("raise_to_max", "Поднимать к максимуму"),
        ("wallet", "Цена с WB Кошельком"),
        ("competitors", "По конкурентам"),
    ]

    rule = models.ForeignKey(RepricerRule, on_delete=models.CASCADE, related_name="article_rules")
    article_id = models.CharField(max_length=100, db_index=True)
    is_enabled = models.BooleanField(default=False)
    strategy = models.CharField(max_length=32, choices=STRATEGY_CHOICES, default="corridor")
    market = models.JSONField(default=dict, blank=True)
    min_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    max_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    target_margin = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("20.00"))
    price_step = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("50.00"))
    max_change_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("10.00"))
    keep_discount = models.BooleanField(default=True)
    include_ad_cost = models.BooleanField(default=False)
    minimum_profit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["article_id"]
        constraints = [
            models.UniqueConstraint(fields=["rule", "article_id"], name="unique_repricer_rule_article"),
        ]
        indexes = [
            models.Index(fields=["rule", "is_enabled"], name="repricer_article_enabled"),
        ]

    def __str__(self):
        return f"{self.article_id}: {self.rule}"


class RepricerLog(models.Model):
    STATUS_CHOICES = [
        ("preview", "Предпросмотр"),
        ("sent", "Отправлено"),
        ("processing", "Проверяется WB"),
        ("applied", "Применено"),
        ("rejected", "Отклонено WB"),
        ("quarantine", "Карантин WB"),
        ("skipped", "Пропущено"),
        ("error", "Ошибка"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="repricer_logs")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="repricer_logs")
    rule = models.ForeignKey(RepricerRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    upload = models.ForeignKey(
        "RepricerUpload",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="logs",
    )
    article_id = models.CharField(max_length=100)
    old_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    new_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    old_base_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    new_base_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    decision = models.CharField(max_length=255, blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="preview")
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "token", "created_at"]),
            models.Index(fields=["rule", "created_at"]),
            models.Index(fields=["article_id", "created_at"]),
        ]


class RepricerUpload(models.Model):
    STATUS_CHOICES = [
        ("pending", "Ожидает WB"),
        ("processing", "Проверяется WB"),
        ("applied", "Применено"),
        ("partial", "Применено частично"),
        ("failed", "Ошибка"),
        ("quarantine", "Карантин WB"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="repricer_uploads")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="repricer_uploads")
    rule = models.ForeignKey(RepricerRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="uploads")
    external_id = models.CharField(max_length=100, blank=True, default="", db_index=True)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="pending", db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    decisions = models.JSONField(default=list, blank=True)
    response = models.JSONField(default=dict, blank=True)
    automation_run_ids = models.JSONField(default=list, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["token", "status", "created_at"]),
            models.Index(fields=["rule", "created_at"]),
        ]
