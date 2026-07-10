from decimal import Decimal

from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class FinanceReportRow(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="finance_report_rows")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="finance_report_rows")
    report_date = models.DateField(verbose_name="Дата отчета")
    article_number = models.CharField(max_length=100, verbose_name="Артикул WB")
    supplier_article = models.CharField(max_length=160, blank=True, verbose_name="Артикул продавца")
    product_name = models.CharField(max_length=255, blank=True, verbose_name="Название товара")
    revenue = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Выручка")
    buyouts = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Выкупы")
    orders = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Количество")
    commission = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Комиссия")
    logistics = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Логистика")
    storage = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Хранение")
    penalties = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Штрафы и удержания")
    ad_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="Реклама")
    payout = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), verbose_name="К выплате")
    raw_payload = models.JSONField(default=dict, blank=True, verbose_name="Сырые данные WB")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "token", "report_date", "article_number")
        indexes = [
            models.Index(fields=["user", "token", "report_date"]),
            models.Index(fields=["article_number", "report_date"]),
        ]
        verbose_name = "Финансовая строка WB"
        verbose_name_plural = "Финансовые строки WB"

    def __str__(self):
        return f"{self.article_number} за {self.report_date}"


class ExternalAnalyticsSnapshot(models.Model):
    SOURCE_CHOICES = [
        ("wb_seller", "WB seller analytics"),
        ("external", "External analytics"),
        ("local_stats", "Local stats"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="external_analytics_snapshots")
    token = models.ForeignKey(UserWBToken, on_delete=models.SET_NULL, null=True, blank=True, related_name="external_analytics_snapshots")
    source = models.CharField(max_length=40, choices=SOURCE_CHOICES, default="local_stats")
    period_start = models.DateField()
    period_end = models.DateField()
    metrics = models.JSONField(default=dict, blank=True)
    raw_payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "source", "created_at"]),
            models.Index(fields=["token", "period_start", "period_end"]),
        ]

    def __str__(self):
        return f"{self.source}: {self.period_start} - {self.period_end}"
