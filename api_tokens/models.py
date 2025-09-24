from django.db import models
from django.core.exceptions import ValidationError
from encrypted_model_fields.fields import EncryptedCharField
from accounts.models import User


class UserWBToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='wb_tokens', verbose_name='Пользователь')
    token_name = models.CharField(max_length=100, default='Основной токен', verbose_name='Название токена')
    wb_api_token = EncryptedCharField(verbose_name='WB API Токен')  # Токен пользователя для WB API
    articul_numbers = models.JSONField(verbose_name='Список артикулов пользователя', default=list)
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата и время создания записи')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата и время изменения записи')

    class Meta:
        unique_together = ['user', 'token_name']
        verbose_name = 'WB API Токен'
        verbose_name_plural = 'WB API Токены'

        indexes = [
            models.Index(fields=['user', 'is_active']),
            models.Index(fields=['created_at']),
        ]

    def clean(self):
        # Проверяем количество токенов пользователя
        if self.user_id:  # Убедимся, что пользователь установлен
            existing_tokens_count = UserWBToken.objects.filter(user=self.user).count()
            if self.pk is None:  # Новая запись
                if existing_tokens_count >= 5:
                    raise ValidationError('Максимальное количество токенов для одного пользователя - 5')
            else:  # Обновление существующей записи
                if existing_tokens_count > 5:
                    raise ValidationError('Максимальное количество токенов для одного пользователя - 5')

    def save(self, *args, **kwargs):
        # Вызываем clean для валидации
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.token_name} ({self.user.username})"