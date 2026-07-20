from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from accounts.models import User


class ProductCost(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="product_costs")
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
        unique_together = ("user", "article_number")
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

