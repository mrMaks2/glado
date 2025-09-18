from encrypted_model_fields.fields import EncryptedCharField
from django.contrib.auth.models import AbstractUser
from django.db import models

class User(AbstractUser):

    SUB_PLANS = (('free', 'Бесплатный'), ('beginner', 'Начинающий'), ('advanced', 'Продвинутый'))

    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')

class UserWBToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='wb_tokens', verbose_name='Пользователь')
    token_name = models.CharField(max_length=100, default='Основной токен', verbose_name='Название токена')
    wb_api_token = EncryptedCharField(max_length=255, verbose_name='WB API Токен')  # Токен пользователя для WB API
    articul_numbers = models.JSONField(verbose_name='Список артикулов пользователя', default=list)
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата и время создания записи')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата и время изменения записи')

    class Meta:
        unique_together = ['user', 'token_name']  # Уникальное сочетание пользователь+название
        verbose_name = 'WB API Токен'
        verbose_name_plural = 'WB API Токены'

        indexes = [
            models.Index(fields=['user', 'is_active']),
            models.Index(fields=['created_at']),
        ]

    def __str__(self):
        return f"{self.token_name} ({self.user.username})"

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