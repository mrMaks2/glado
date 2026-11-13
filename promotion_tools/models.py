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
    PLACEMENT_CHOICES = [
        ("combined", "Поиск и рекомендации"),
        ("search", "Поиск"),
        ("recommendations", "Рекомендации"),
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
    placement = models.CharField(max_length=20, choices=PLACEMENT_CHOICES, default="search")
    min_bid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("150.00"))
    max_bid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("1500.00"))
    bid_step = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("50.00"))
    daily_budget = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    budget_stop_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("95.00"))
    auto_resume_after_budget = models.BooleanField(default=True)
    use_wb_recommendations = models.BooleanField(default=True)
    attribution_days = models.PositiveSmallIntegerField(default=7)
    cooldown_minutes = models.PositiveIntegerField(default=180)
    min_views = models.PositiveIntegerField(default=500)
    min_clicks = models.PositiveIntegerField(default=10)
    min_spend = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("100.00"))
    budget_paused_campaign_ids = models.JSONField(default=list, blank=True)
    budget_paused_on = models.DateField(null=True, blank=True)
    last_budget_spend = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    last_budget_checked_at = models.DateTimeField(null=True, blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_applied_at = models.DateTimeField(null=True, blank=True)
    last_snapshot_key = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "token", "name")
        indexes = [
            models.Index(fields=["user", "token", "is_enabled"]),
            models.Index(fields=["last_run_at"]),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(min_bid__gte=Decimal("0.01")), name="autobid_min_bid_positive"),
            models.CheckConstraint(condition=models.Q(max_bid__gte=models.F("min_bid")), name="autobid_max_bid_gte_min"),
            models.CheckConstraint(condition=models.Q(bid_step__gte=Decimal("0.01")), name="autobid_step_positive"),
            models.CheckConstraint(condition=models.Q(daily_budget__gte=0), name="autobid_budget_nonnegative"),
            models.CheckConstraint(
                condition=models.Q(budget_stop_percent__gte=50, budget_stop_percent__lte=100),
                name="autobid_stop_percent_range",
            ),
        ]

    def __str__(self):
        return f"{self.name}: {self.token}"


class AutoBidderLog(models.Model):
    STATUS_CHOICES = [
        ("preview", "Preview"),
        ("planned", "Planned"),
        ("sent", "Sent"),
        ("processing", "Verification pending"),
        ("applied", "Applied"),
        ("rejected", "Rejected"),
        ("budget_paused", "Budget paused"),
        ("blocked", "Blocked"),
        ("skipped", "Skipped"),
        ("error", "Error"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="autobidder_logs")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="autobidder_logs")
    rule = models.ForeignKey(AutoBidderRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    campaign_id = models.CharField(max_length=80, blank=True)
    article_id = models.CharField(max_length=100, blank=True)
    old_bid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    new_bid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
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
