from django.db import models
from accounts.models import User

class UserResidual(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, verbose_name='Пользователь', related_name='residual_settings')
    min_residual = models.IntegerField(default=50, verbose_name='Минимальный остаток')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Настройка минимального остатка'
        verbose_name_plural = 'Настройки минимальных остатков'

    def __str__(self):
        return f"{self.user.email} - мин.остаток: {self.min_residual}"