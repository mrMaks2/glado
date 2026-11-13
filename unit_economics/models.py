from datetime import date
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from accounts.models import User


class ProductCost(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="product_costs")
    token = models.ForeignKey(
        "api_tokens.UserWBToken", on_delete=models.CASCADE, related_name="product_costs", null=True, blank=True,
    )
    effective_from = models.DateField(default=date(1970, 1, 1), verbose_name="Действует с")
    article_number = models.CharField(max_length=100, verbose_name="Артикул WB")
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Себестоимость")
    packaging_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Упаковка")
    other_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Прочие расходы")
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("6.00"), verbose_name="Налог, %")
    wb_commission_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("100.00"))],
        verbose_name="Комиссия WB, %",
    )
    logistics_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Логистика на выкуп",
    )
    storage_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Хранение на выкуп",
    )
    penalty_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Штрафы на выкуп",
    )
    paid_acceptance_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Платная приёмка на выкуп",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["token", "article_number", "effective_from"], name="unique_cabinet_cost_version"),
            models.UniqueConstraint(
                fields=["user", "article_number", "effective_from"], condition=models.Q(token__isnull=True),
                name="unique_legacy_cost_version",
            ),
        ]
        indexes = [models.Index(fields=["user", "article_number"])]
        verbose_name = "Себестоимость товара"
        verbose_name_plural = "Себестоимость товаров"

    def __str__(self):
        return f"{self.article_number}: {self.cost_price}"

    @property
    def direct_unit_cost(self):
        """Закупка и расходы продавца на одну выкупленную единицу."""
        return self.cost_price + self.packaging_cost + self.other_cost

    @property
    def wb_unit_cost(self):
        """Средние операционные расходы WB на одну выкупленную единицу."""
        return self.logistics_cost + self.storage_cost + self.penalty_cost + self.paid_acceptance_cost


class ProductStrategy(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE, related_name="product_strategies")
    article_number = models.CharField(max_length=100)
    is_enabled = models.BooleanField(default=True)
    minimum_profit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    next_supply_date = models.DateField(null=True, blank=True)
    safety_days = models.PositiveIntegerField(default=3)
    daily_demand = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="updated_product_strategies")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["token", "article_number"], name="unique_product_strategy")]


class FinancialReportImport(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE, related_name="financial_imports")
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    filename = models.CharField(max_length=255, blank=True)
    content_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["token", "content_hash"], name="unique_financial_import")]


class FinancialOperation(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE, related_name="financial_operations")
    source_import = models.ForeignKey(FinancialReportImport, on_delete=models.PROTECT, related_name="operations")
    external_id = models.CharField(max_length=100)
    article_number = models.CharField(max_length=100, blank=True)
    operation_date = models.DateField(db_index=True)
    operation_name = models.CharField(max_length=255)
    raw = models.JSONField()
    values = models.JSONField()
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["token", "external_id"], name="unique_financial_operation")]
        indexes = [models.Index(fields=["token", "article_number", "operation_date"])]


class FinancialOperationRevision(models.Model):
    operation = models.ForeignKey(FinancialOperation, on_delete=models.CASCADE, related_name="revisions")
    revision = models.PositiveIntegerField()
    source_import = models.ForeignKey(FinancialReportImport, on_delete=models.PROTECT)
    raw = models.JSONField()
    values = models.JSONField()
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["operation", "revision"], name="unique_finance_revision")]


class FinancialImportPreview(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    actor = models.ForeignKey(User, on_delete=models.CASCADE)
    filename = models.CharField(max_length=255)
    rows = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class FinancialReconciliation(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    date_from = models.DateField()
    date_to = models.DateField()
    report_totals = models.JSONField(default=dict)
    bank_payment = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    bank_date = models.DateField(null=True)
    reference = models.CharField(max_length=255, blank=True)
    revision = models.PositiveIntegerField(default=1)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["token", "date_from", "date_to"], name="unique_finance_reconciliation")]


class CommercialActionPlan(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    article_number = models.CharField(max_length=100)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    snapshot = models.JSONField()
    data_version = models.CharField(max_length=64)
    steps = models.JSONField(default=list)
    status = models.CharField(max_length=32, default="draft")
    revision = models.PositiveIntegerField(default=1)
    confirmed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="confirmed_commercial_plans")
    confirmed_at = models.DateTimeField(null=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ProductExecutionLock(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    article_number = models.CharField(max_length=100)
    owner = models.CharField(max_length=100, blank=True)
    reference = models.JSONField(default=dict)
    acquired_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["token", "article_number"], name="unique_product_execution_lock")]

