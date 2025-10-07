from django.db import models
from accounts.models import UserProfile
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
        'beginner': {
            'amount': 999.00,
            'duration_days': 30,
            'name': 'Начинающий'
        },
        'advanced': {
            'amount': 1499.00,
            'duration_days': 30,
            'name': 'Продвинутый'
        }
    }
    
    user = models.ForeignKey(AuthUser, on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='Сумма')
    subscription_plan = models.CharField(max_length=20, choices=UserProfile.SUB_PLANS, verbose_name='Тариф')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW', verbose_name='Статус')
    tbank_payment_id = models.CharField(max_length=100, blank=True, verbose_name='ID платежа Т-Банк')
    tbank_order_id = models.CharField(max_length=100, blank=True, verbose_name='ID заказа Т-Банк')
    payment_url = models.URLField(blank=True, verbose_name='Ссылка для оплаты')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлен')
    
    class Meta:
        verbose_name = "Платеж"
        verbose_name_plural = "Платежи"
        ordering = ['-created_at']

    def can_be_deleted(self):
        """Проверяет, можно ли удалить платеж"""
        return self.status in ['NEW', 'pending']
    
    def __str__(self):
        return f"Платеж {self.id} - {self.user.username} - {self.amount} руб."