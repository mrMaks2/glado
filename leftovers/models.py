from django.db import models
from accounts.models import User


class UserResidual(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        verbose_name="Пользователь",
        related_name="residual_settings",
    )
    min_residual = models.IntegerField(default=50, verbose_name="Минимальный остаток")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Настройка минимального остатка"
        verbose_name_plural = "Настройки минимальных остатков"

    def __str__(self):
        return f"{self.user.email} - мин.остаток: {self.min_residual}"


class Supplier(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    contact = models.CharField(max_length=500, blank=True)
    lead_time_days = models.PositiveIntegerField(default=14)
    pack_size = models.PositiveIntegerField(default=1)
    minimum_order = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "name"], name="unique_supplier_cabinet"
            )
        ]


class PurchaseOrder(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    reference = models.CharField(max_length=100)
    status = models.CharField(max_length=20, default="draft")
    revision = models.PositiveIntegerField(default=1)
    ordered_on = models.DateField(null=True)
    expected_on = models.DateField()
    received_on = models.DateField(null=True)
    lines = models.JSONField(default=list)
    payments = models.JSONField(default=list)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "reference"], name="unique_purchase_reference"
            )
        ]


class PurchaseOrderRevision(models.Model):
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.CASCADE, related_name="history"
    )
    revision = models.PositiveIntegerField()
    snapshot = models.JSONField()
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order", "revision"], name="unique_purchase_revision"
            )
        ]


class PurchaseDraft(models.Model):
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    revision = models.PositiveIntegerField(default=1)
    inputs = models.JSONField()
    scenarios = models.JSONField()
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "name", "revision"],
                name="unique_purchase_draft_version",
            )
        ]
