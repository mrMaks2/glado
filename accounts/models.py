from django.contrib.auth.models import AbstractUser
from django.db import models

class User(AbstractUser):

    SUB_PLANS = (('free', 'Бесплатный'), ('beginner', 'Начинающий'), ('advanced', 'Продвинутый'))

    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')


class TrackedItem(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='tracked_items')
    nm_id = models.BigIntegerField()  # Артикул WB
    created_at = models.DateTimeField(auto_now_add=True)

class ItemHistory(models.Model):
    tracked_item = models.ForeignKey(TrackedItem, on_delete=models.CASCADE, related_name='history')
    # Все данные, которые мы получаем с WB API на момент запроса
    data = models.JSONField()  # { "price": 999, "stock": 123, ... }
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['tracked_item', 'created_at']),
            models.Index(fields=['created_at']),  # Для быстроты отчетов по времени
        ]