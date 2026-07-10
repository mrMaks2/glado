from decimal import Decimal

from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class RepricerRule(models.Model):
    STRATEGY_CHOICES = [
        ("corridor", "Коридор цен"),
        ("target_margin", "Целевая маржа"),
        ("raise_to_max", "Поднимать к максимуму"),
    ]
    ROUNDING_CHOICES = [
        ("none", "Без округления"),
        ("9", "До 9"),
        ("90", "До 90"),
        ("99", "До 99"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="repricer_rules")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="repricer_rules")
    name = models.CharField(max_length=120, default="Репрайсер WB")
    is_enabled = models.BooleanField(default=False)
    strategy = models.CharField(max_length=32, choices=STRATEGY_CHOICES, default="corridor")
    article_ids = models.JSONField(default=list, blank=True)
    min_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    max_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    target_margin = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("20.00"))
    price_step = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("50.00"))
    max_change_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("10.00"))
    rounding = models.CharField(max_length=12, choices=ROUNDING_CHOICES, default="9")
    keep_discount = models.BooleanField(default=True)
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


class RepricerLog(models.Model):
    STATUS_CHOICES = [
        ("preview", "Предпросмотр"),
        ("sent", "Отправлено"),
        ("skipped", "Пропущено"),
        ("error", "Ошибка"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="repricer_logs")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="repricer_logs")
    rule = models.ForeignKey(RepricerRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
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
