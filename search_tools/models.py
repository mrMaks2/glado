from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class SeoTrackingRule(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="seo_tracking_rules")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="seo_tracking_rules")
    name = models.CharField(max_length=120, default="SEO-трекинг WB")
    article_id = models.CharField(max_length=100)
    keywords = models.JSONField(default=list)
    is_enabled = models.BooleanField(default=False)
    max_pages = models.PositiveSmallIntegerField(default=3)
    region_name = models.CharField(max_length=120, default="Москва")
    destination = models.CharField(max_length=40, default="-1257786")
    last_status = models.CharField(max_length=24, default="idle")
    last_error = models.TextField(blank=True, default="")
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "token", "article_id", "name")
        indexes = [
            models.Index(fields=["user", "token", "is_enabled"]),
            models.Index(fields=["article_id"]),
        ]

    def __str__(self):
        return f"{self.article_id}: {self.name}"


class SeoTrackingSnapshot(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="seo_tracking_snapshots")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="seo_tracking_snapshots")
    rule = models.ForeignKey(SeoTrackingRule, on_delete=models.CASCADE, related_name="snapshots")
    article_id = models.CharField(max_length=100)
    keyword = models.CharField(max_length=255)
    rank = models.PositiveIntegerField(null=True, blank=True)
    page = models.PositiveSmallIntegerField(null=True, blank=True)
    position = models.PositiveSmallIntegerField(null=True, blank=True)
    source = models.CharField(max_length=80, default="wb_search")
    region_name = models.CharField(max_length=120, default="Москва")
    destination = models.CharField(max_length=40, default="-1257786")
    raw_payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "token", "created_at"]),
            models.Index(fields=["article_id", "keyword", "created_at"]),
        ]
