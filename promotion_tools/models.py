from decimal import Decimal

from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class AutoBidderRule(models.Model):
    STRATEGY_CHOICES = [
        ("target_cpo", "Target CPO"),
        ("target_cpc", "Target CPC"),
        ("growth", "Growth"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="autobidder_rules")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="autobidder_rules")
    name = models.CharField(max_length=120, default="Автобиддер WB")
    is_enabled = models.BooleanField(default=False)
    strategy = models.CharField(max_length=32, choices=STRATEGY_CHOICES, default="target_cpo")
    campaign_ids = models.JSONField(default=list, blank=True)
    article_ids = models.JSONField(default=list, blank=True)
    target_cpo = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("350.00"))
    target_cpc = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("35.00"))
    min_bid = models.PositiveIntegerField(default=150)
    max_bid = models.PositiveIntegerField(default=1500)
    bid_step = models.PositiveIntegerField(default=50)
    daily_budget = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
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


class AutoBidderLog(models.Model):
    STATUS_CHOICES = [
        ("preview", "Preview"),
        ("planned", "Planned"),
        ("sent", "Sent"),
        ("skipped", "Skipped"),
        ("error", "Error"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="autobidder_logs")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="autobidder_logs")
    rule = models.ForeignKey(AutoBidderRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    campaign_id = models.CharField(max_length=80, blank=True)
    article_id = models.CharField(max_length=100, blank=True)
    old_bid = models.PositiveIntegerField(default=0)
    new_bid = models.PositiveIntegerField(default=0)
    decision = models.CharField(max_length=255, blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="planned")
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "token", "created_at"]),
            models.Index(fields=["rule", "created_at"]),
        ]
