from django.db import models
from encrypted_model_fields.fields import EncryptedCharField
from accounts.models import User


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