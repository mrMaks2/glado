from django.db import models
from accounts.models import UserProfile
from django.contrib.auth.models import User as AuthUser

# Create your models here.
class Payment(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Ожидает оплаты'),
        ('succeeded', 'Оплачен'),
        ('canceled', 'Отменен'),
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
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Статус')
    yookassa_id = models.CharField(max_length=100, blank=True, verbose_name='ID платежа ЮKassa')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлен')
    
    class Meta:
        verbose_name = "Платеж"
        verbose_name_plural = "Платежи"
        ordering = ['-created_at']

    def can_be_deleted(self):
        """Проверяет, можно ли удалить платеж"""
        # Можно удалять только pending платежи, которые не были оплачены
        return self.status == 'pending'
    
    def __str__(self):
        return f"Платеж {self.id} - {self.user.username} - {self.amount} руб."

