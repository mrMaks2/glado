# models.py - добавляем модели для платежей
from django.contrib.auth.models import User as AuthUser
from django.db import models
from encrypted_model_fields.fields import EncryptedCharField

class UserProfile(models.Model):
    SUB_PLANS = (
        ('free', 'Бесплатный'), 
        ('beginner', 'Начинающий'), 
        ('advanced', 'Продвинутый'), 
        ('expired', 'Истекший')
    )

    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='profile')
    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    user_agreement = models.BooleanField(default=False, verbose_name='Пользовательское соглашение')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    subscription_end = models.DateTimeField(null=True, blank=True, verbose_name='Окончание подписки')

    class Meta:
        verbose_name = "Профиль пользователя"
        verbose_name_plural = "Профили пользователей"

    def is_subscription_active(self):
        from django.utils import timezone
        if self.subscription_end:
            return self.subscription_end > timezone.now()
        return False

class Payment(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Ожидает оплаты'),
        ('succeeded', 'Оплачен'),
        ('canceled', 'Отменен'),
    ]
    
    SUBSCRIPTION_PLANS = {
        'beginner': {
            'amount': 299.00,
            'duration_days': 30,
            'name': 'Начинающий'
        },
        'advanced': {
            'amount': 799.00,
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

class Subscription(models.Model):
    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='subscription')
    plan = models.CharField(max_length=20, choices=UserProfile.SUB_PLANS, verbose_name='Тариф')
    start_date = models.DateTimeField(auto_now_add=True, verbose_name='Начало подписки')
    end_date = models.DateTimeField(verbose_name='Окончание подписки')
    is_active = models.BooleanField(default=True, verbose_name='Активна')
    
    class Meta:
        verbose_name = "Подписка"
        verbose_name_plural = "Подписки"

# Дополняем User proxy модель
class User(AuthUser):
    class Meta:
        proxy = True

    @property
    def profile(self):
        return UserProfile.objects.get_or_create(user=self)[0]

    @property
    def subscription_plan(self):
        return self.profile.subscription_plan

    @subscription_plan.setter
    def subscription_plan(self, value):
        profile = self.profile
        profile.subscription_plan = value
        profile.save()

    @property
    def is_active_custom(self):
        return self.profile.is_active

    @is_active_custom.setter
    def is_active_custom(self, value):
        profile = self.profile
        profile.is_active = value
        profile.save()

    @property
    def user_agreement(self):
        return self.profile.user_agreement

    @user_agreement.setter
    def user_agreement(self, value):
        profile = self.profile
        profile.user_agreement = value
        profile.save()
        
    @property
    def active_subscription(self):
        """Активная подписка пользователя"""
        try:
            return self.subscription
        except Subscription.DoesNotExist:
            return None
            
    def has_active_subscription(self):
        """Проверяет есть ли активная подписка"""
        subscription = self.active_subscription
        if subscription and subscription.is_active:
            from django.utils import timezone
            return subscription.end_date > timezone.now()
        return False