from decimal import Decimal

from django.db import models

from accounts.models import User


class ProductCost(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="product_costs")
    article_number = models.CharField(max_length=100, verbose_name="Артикул WB")
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Себестоимость")
    packaging_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Упаковка")
    other_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"), verbose_name="Прочие расходы")
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("6.00"), verbose_name="Налог, %")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "article_number")
        indexes = [models.Index(fields=["user", "article_number"])]
        verbose_name = "Себестоимость товара"
        verbose_name_plural = "Себестоимость товаров"

    def __str__(self):
        return f"{self.article_number}: {self.cost_price}"

