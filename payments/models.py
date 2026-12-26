from django.db import models
from accounts.models import UserProfile
from accounts.plans import PLAN_DEFINITIONS
from django.contrib.auth.models import User as AuthUser

class Payment(models.Model):
    STATUS_CHOICES = [
        ('NEW', 'Новый'),
        ('FORM_SHOWED', 'Показана форма'),
        ('DEADLINE_EXPIRED', 'Истек срок оплаты'),
        ('CANCELED', 'Отменен'),
        ('PREAUTHORIZING', 'Предавторизация'),
        ('AUTHORIZING', 'Авторизация'),
        ('AUTHORIZED', 'Авторизован'),
        ('AUTH_FAIL', 'Ошибка авторизации'),
        ('REJECTED', 'Отклонен'),
        ('3DS_CHECKING', 'Проверка по 3-D Secure'),
        ('3DS_CHECKED', 'Проверен по 3-D Secure'),
        ('REVERSING', 'Реверсирование'),
        ('PARTIAL_REVERSED', 'Частично реверсирован'),
        ('REVERSED', 'Реверсирован'),
        ('CONFIRMING', 'Подтверждение'),
        ('CONFIRMED', 'Подтвержден'),
        ('REFUNDING', 'Возврат'),
        ('PARTIAL_REFUNDED', 'Частично возвращен'),
        ('REFUNDED', 'Возвращен'),
        ('succeeded', 'Успешно оплачен'),  # Для совместимости
        ('pending', 'Ожидает оплаты'),     # Для совместимости
        ('canceled', 'Отменен'),           # Для совместимости
    ]
    
    SUBSCRIPTION_PLANS = {
        key: value
        for key, value in PLAN_DEFINITIONS.items()
        if value["amount"] > 0
    }

    ACTION_CHOICES = [
        ('purchase', 'Покупка'),
        ('renew', 'Продление'),
        ('upgrade', 'Повышение тарифа'),
    ]
    
    user = models.ForeignKey(AuthUser, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='Сумма')
    subscription_plan = models.CharField(max_length=20, choices=UserProfile.SUB_PLANS, verbose_name='Тариф')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW', verbose_name='Статус')
    tbank_payment_id = models.CharField(max_length=100, blank=True, verbose_name='ID платежа Т-Банк')
    tbank_order_id = models.CharField(max_length=100, blank=True, verbose_name='ID заказа Т-Банк')
    payment_url = models.URLField(blank=True, verbose_name='Ссылка для оплаты')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES, default='purchase', verbose_name='Действие')
    previous_plan = models.CharField(max_length=20, blank=True, default='', verbose_name='Предыдущий тариф')
    period_start = models.DateTimeField(null=True, blank=True, verbose_name='Начало оплаченного периода')
    period_end = models.DateTimeField(null=True, blank=True, verbose_name='Конец оплаченного периода')
    contract_snapshot = models.JSONField(default=dict, blank=True, editable=False, verbose_name='Условия заказа')
    refunded_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name='Сумма возврата')
    refunded_at = models.DateTimeField(null=True, blank=True, verbose_name='Дата возврата')
    entitlement_applied_at = models.DateTimeField(null=True, blank=True, editable=False)
    entitlement_revoked_at = models.DateTimeField(null=True, blank=True, editable=False)
    entitlement_seconds = models.PositiveIntegerField(default=0, editable=False)
    reconciliation_reason = models.CharField(max_length=80, blank=True, default='', editable=False, verbose_name='Причина ручной сверки')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлен')
    
    class Meta:
        verbose_name = "Платеж"
        verbose_name_plural = "Платежи"
        ordering = ['-created_at']

    def can_be_deleted(self):
        """Проверяет, можно ли удалить платеж"""
        # A bank may confirm an outstanding order after this page is closed.
        # Keep its correlation row permanently once Init assigned an ID.
        return self.status in ['NEW', 'pending'] and not self.tbank_payment_id
    
    def __str__(self):
        return f"Платеж {self.id} - {self.user.username} - {self.amount} руб."


class PaymentNotification(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name='notifications')
    fingerprint = models.CharField(max_length=64)
    bank_status = models.CharField(max_length=32)
    amount_kopecks = models.PositiveBigIntegerField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['payment', 'fingerprint'], name='unique_payment_notification')]


class SubscriptionChange(models.Model):
    CHANGE_CHOICES = [
        ('started', 'Подписка оформлена'),
        ('renewed', 'Подписка продлена'),
        ('upgraded', 'Тариф повышен'),
        ('downgrade_scheduled', 'Понижение запланировано'),
        ('canceled', 'Подписка отключена'),
        ('expired', 'Подписка истекла'),
        ('refunded', 'Возврат'),
    ]

    user = models.ForeignKey(AuthUser, on_delete=models.CASCADE, related_name='subscription_changes')
    payment = models.ForeignKey(Payment, on_delete=models.SET_NULL, null=True, blank=True, related_name='subscription_changes')
    change_type = models.CharField(max_length=32, choices=CHANGE_CHOICES)
    from_plan = models.CharField(max_length=20, blank=True, default='')
    to_plan = models.CharField(max_length=20, blank=True, default='')
    effective_at = models.DateTimeField()
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'created_at'])]
