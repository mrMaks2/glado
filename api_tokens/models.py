from datetime import timedelta

from django.db import models
from django.db.models import Q
from django.core.exceptions import ValidationError
from encrypted_model_fields.fields import EncryptedCharField
from accounts.models import User
from django.utils import timezone
from accounts.entitlements import plan_limit
from .security import token_fingerprint


TOKEN_RETENTION_DAYS = 7


class UserWBTokenManager(models.Manager):
    def get_active_tokens(self, user=None):
        """Получить активные токены (все или для конкретного пользователя)"""
        queryset = self.filter(deleted_at__isnull=True)
        if user:
            queryset = queryset.filter(user=user)
        return queryset
    
    def active(self):
        """Активные токены (для использования в цепочках запросов)"""
        return self.filter(deleted_at__isnull=True)


class UserWBToken(models.Model):
    TOKEN_TYPE_CHOICES = [
        ("basic", "Basic Token"),
        ("unknown", "Не определён"),
    ]
    INITIAL_SYNC_STATUS_CHOICES = [
        ("pending", "Ожидает"),
        ("running", "Выполняется"),
        ("completed", "Завершена"),
        ("failed", "Ошибка"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='wb_tokens', verbose_name='Пользователь')
    token_name = models.CharField(max_length=100, default='Основной токен', verbose_name='Название токена')
    wb_api_token = EncryptedCharField(verbose_name='WB API Токен')
    articul_numbers = models.JSONField(verbose_name='Список артикулов пользователя', default=list)
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата и время создания записи')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата и время изменения записи')
    deleted_at = models.DateTimeField(null=True, blank=True, verbose_name='Дата и время удаления')
    token_hash = models.CharField(max_length=64, verbose_name='Хэш токена')
    has_jem = models.BooleanField(default=False, verbose_name='Подписка "Джем" активна')
    seller_id = models.CharField(max_length=64, blank=True, default='', db_index=True, verbose_name='WB seller ID')
    articles_synced_at = models.DateTimeField(null=True, blank=True, verbose_name="Дата синхронизации товаров")
    initial_sync_status = models.CharField(
        max_length=16,
        choices=INITIAL_SYNC_STATUS_CHOICES,
        default="pending",
        db_index=True,
        verbose_name="Статус первичной синхронизации",
    )
    initial_sync_task_id = models.CharField(max_length=255, blank=True, default="", verbose_name="ID задачи первичной синхронизации")
    initial_sync_error = models.TextField(blank=True, default="", verbose_name="Ошибка первичной синхронизации")
    initial_sync_started_at = models.DateTimeField(null=True, blank=True, verbose_name="Начало первичной синхронизации")
    initial_sync_completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Завершение первичной синхронизации")
    token_permissions = models.JSONField(default=list, blank=True, verbose_name="Категории доступа WB")
    token_read_only = models.BooleanField(default=False, verbose_name="Только чтение")
    token_type = models.CharField(
        max_length=16,
        choices=TOKEN_TYPE_CHOICES,
        default="unknown",
        db_index=True,
        verbose_name="Тип WB API токена",
    )
    token_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="Токен истекает")
    last_auth_error = models.CharField(max_length=255, blank=True, default="", verbose_name="Последняя ошибка авторизации")

    objects = UserWBTokenManager()  # Кастомный менеджер

    class Meta:
        verbose_name = 'WB API Токен'
        verbose_name_plural = 'WB API Токены'

        indexes = [
            models.Index(fields=['user', 'is_active']),
            models.Index(fields=['created_at']),
            models.Index(fields=['deleted_at']),
            models.Index(fields=['token_hash']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'token_name'],
                condition=Q(deleted_at__isnull=True),
                name='unique_active_wb_token_name',
            ),
            models.UniqueConstraint(
                fields=['token_hash'],
                condition=Q(deleted_at__isnull=True),
                name='unique_active_wb_token_hash',
            ),
        ]

    def save(self, *args, **kwargs):
        # Store only a keyed, non-reversible fingerprint for equality checks.
        if self.wb_api_token:
            fingerprint = token_fingerprint(self.wb_api_token)
            if self.token_hash != fingerprint:
                self.token_hash = fingerprint
        
        # Проверяем количество активных токенов пользователя
        if self.user_id:
            active_tokens_count = UserWBToken.objects.get_active_tokens(user=self.user).count()
            
            # Direct model creation is used by imports/tests before billing is
            # attached; the API still requires an active entitlement.
            allowed_tokens = plan_limit(self.user, "wb_cabinets", default=1, own_subscription=True)
            if allowed_tokens is not None:
                if self.pk is None and active_tokens_count >= allowed_tokens:
                    raise ValidationError(f'Лимит кабинетов для текущего тарифа: {allowed_tokens}')
                if self.pk is not None and active_tokens_count > allowed_tokens:
                    raise ValidationError(f'Лимит кабинетов для текущего тарифа: {allowed_tokens}')
        
        super().save(*args, **kwargs)

    def delete(self, soft_delete=True, *args, **kwargs):
        """Soft-delete for seven days; cleanup removes it permanently afterwards."""
        if soft_delete:
            now = timezone.now()
            self.deleted_at = now
            self.is_active = False
            update_fields = ['deleted_at', 'is_active', 'updated_at']
            if self.initial_sync_status in {'pending', 'running'}:
                self.initial_sync_status = 'failed'
                self.initial_sync_error = 'Синхронизация остановлена: кабинет отключён.'
                self.initial_sync_completed_at = now
                update_fields.extend(['initial_sync_status', 'initial_sync_error', 'initial_sync_completed_at'])
            self.save(update_fields=update_fields)
        else:
            super().delete(*args, **kwargs)

    def restore(self):
        if not self.deleted_at:
            return self
        if self.deleted_at <= timezone.now() - timedelta(days=TOKEN_RETENTION_DAYS):
            raise ValidationError("Срок восстановления токена истёк. Подключите новый WB API токен.")
        self.deleted_at = None
        self.is_active = True
        self.save(update_fields=['deleted_at', 'is_active', 'updated_at'])
        return self

    @classmethod
    def find_by_token_value(cls, token_value):
        """Поиск токена по его non-reversible fingerprint."""
        token_hash = token_fingerprint(token_value)
        return cls.objects.filter(token_hash=token_hash).first()

    def __str__(self):
        return f"{self.token_name}"


# Менеджер для удобной работы с активными токенами
class ActiveTokenManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


# Добавляем кастомный менеджер в модель
UserWBToken.active_objects = ActiveTokenManager()
