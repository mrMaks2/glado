from django.contrib.auth.models import User as AuthUser
from django.db import models
from django.utils import timezone

class UserProfile(models.Model):
    SUB_PLANS = (
        ('free', 'Бесплатный'), 
        ('beginner', 'Базовый'), 
        ('advanced', 'Премиум'), 
        ('expired', 'Истекший')
    )

    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='profile')
    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    user_agreement = models.BooleanField(default=False, verbose_name='Пользовательское соглашение')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    subscription_end = models.DateTimeField(null=True, blank=True, verbose_name='Окончание подписки')
    email_verified_at = models.DateTimeField(null=True, blank=True, verbose_name='Email подтверждён')
    email_verification_pending = models.BooleanField(default=False, verbose_name='Ожидает подтверждения email')

    class Meta:
        verbose_name = "Профиль пользователя"
        verbose_name_plural = "Профили пользователей"

    def is_subscription_active(self):
        from django.utils import timezone
        if self.subscription_end:
            return self.subscription_end > timezone.now()
        return False
    
class Subscription(models.Model):
    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='subscription')
    plan = models.CharField(max_length=20, choices=UserProfile.SUB_PLANS, verbose_name='Тариф')
    start_date = models.DateTimeField(auto_now_add=True, verbose_name='Начало подписки')
    end_date = models.DateTimeField(verbose_name='Окончание подписки')
    is_active = models.BooleanField(default=True, verbose_name='Активна')
    
    class Meta:
        verbose_name = "Подписка"
        verbose_name_plural = "Подписки"

    def __str__(self):
        return f"{self.plan} ({self.user.username})"
    
# Дополняем User proxy модель
class User(AuthUser):
    class Meta:
        proxy = True
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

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
        # Проверяем через модель Subscription
        try:
            subscription = self.subscription
            if subscription and subscription.is_active:
                return subscription.end_date > timezone.now()
        except Subscription.DoesNotExist:
            pass
        
        # Дополнительная проверка через профиль
        profile = self.profile
        if profile.subscription_end:
            return (profile.subscription_end > timezone.now() and 
                    profile.subscription_plan not in ['free', 'expired'])
        
        return False

    def can_access_premium_features(self):
        """Метод для проверки доступа к премиум функциям"""
        return self.has_active_subscription() or self.subscription_plan not in ['free', 'expired']
    

class TrafficSource(models.Model):
    """Модель для отслеживания источников трафика пользователей"""
    user = models.ForeignKey(AuthUser, on_delete=models.CASCADE, related_name='traffic_sources', null=True, blank=True)
    visitor_id = models.CharField(max_length=36, blank=True, null=True, db_index=True) 
    session_key = models.CharField(max_length=40, db_index=True)
    
    # UTM-метки
    utm_source = models.CharField(max_length=100, blank=True, null=True, verbose_name='Источник')
    utm_medium = models.CharField(max_length=100, blank=True, null=True, verbose_name='Тип трафика')
    utm_campaign = models.CharField(max_length=100, blank=True, null=True, verbose_name='Кампания')
    utm_term = models.CharField(max_length=100, blank=True, null=True, verbose_name='Ключевое слово')
    utm_content = models.CharField(max_length=100, blank=True, null=True, verbose_name='Контент')
    
    # Дополнительные данные
    referer = models.URLField(max_length=2048, blank=True, null=True, verbose_name='URL предыдущей страницы')
    landing_page = models.URLField(max_length=2048, verbose_name='Целевая страница входа')
    ip_address = models.GenericIPAddressField(blank=True, null=True, verbose_name='IP адрес')
    user_agent = models.TextField(blank=True, null=True, verbose_name='User Agent')
    is_human = models.BooleanField(default=False, verbose_name='Реальный посетитель')
    
    # Временные метки
    first_visit = models.DateTimeField(auto_now_add=True, verbose_name='Первый визит')
    last_activity = models.DateTimeField(auto_now=True, verbose_name='Последняя активность')
    
    # Статус
    converted = models.BooleanField(default=False, verbose_name='Конвертирован')
    converted_at = models.DateTimeField(blank=True, null=True, verbose_name='Время конвертации')
    
    class Meta:
        verbose_name = "Источник трафика"
        verbose_name_plural = "Источники трафика"
        indexes = [
            models.Index(fields=['utm_source', 'utm_medium']),
            models.Index(fields=['first_visit']),
            models.Index(fields=['converted']),
            models.Index(fields=['is_human', 'first_visit']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['visitor_id'],
                condition=models.Q(visitor_id__isnull=False),
                name='unique_traffic_visitor_id',
            ),
            models.UniqueConstraint(
                fields=['user'],
                condition=models.Q(user__isnull=False),
                name='unique_traffic_user',
            ),
        ]
    
    def __str__(self):
        user_part = self.user.username if self.user else "Anonymous"
        source_part = self.utm_source or "direct"
        medium_part = self.utm_medium or "unknown"
        return f"{user_part} - {source_part} ({medium_part})"
    
    def mark_converted(self):
        """Отметить пользователя как конвертированного"""
        self.converted = True
        self.converted_at = timezone.now()
        self.save()
