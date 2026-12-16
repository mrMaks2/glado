from django.contrib.auth.models import User as AuthUser
from django.db import models
from django.utils import timezone

from .plans import PLAN_CHOICES

class UserProfile(models.Model):
    # Kept for compatibility with existing migrations and admin/forms. Access
    # decisions must use Subscription through accounts.entitlements.
    SUB_PLANS = PLAN_CHOICES

    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='profile')
    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    user_agreement = models.BooleanField(default=False, verbose_name='Пользовательское соглашение')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')
    subscription_end = models.DateTimeField(null=True, blank=True, verbose_name='Окончание подписки')
    email_verified_at = models.DateTimeField(null=True, blank=True, verbose_name='Email подтверждён')
    email_verification_pending = models.BooleanField(default=False, verbose_name='Ожидает подтверждения email')
    pending_email = models.EmailField(blank=True, default='', verbose_name='Новый email ожидает подтверждения')
    agreement_version = models.CharField(max_length=40, blank=True, default='', verbose_name='Версия документов')
    agreement_accepted_at = models.DateTimeField(null=True, blank=True, verbose_name='Документы приняты')
    agreement_ip = models.GenericIPAddressField(null=True, blank=True, verbose_name='IP принятия документов')
    agreement_user_agent = models.TextField(blank=True, default='', verbose_name='User-Agent принятия документов')
    agreement_snapshot = models.JSONField(default=dict, blank=True, editable=False, verbose_name='Принятые условия')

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
    auto_renew = models.BooleanField(default=False, verbose_name='Автопродление')
    cancel_at_period_end = models.BooleanField(default=False, verbose_name='Отключить в конце периода')
    next_plan = models.CharField(max_length=20, choices=PLAN_CHOICES, null=True, blank=True, verbose_name='Следующий тариф')
    legacy_limits_until = models.DateTimeField(null=True, blank=True, editable=False)
    usage_anchor_at = models.DateTimeField(null=True, blank=True, editable=False, verbose_name='Начало цикла квот')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлена')
    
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
        """Check the canonical Subscription record, never the profile cache."""
        from .entitlements import has_entitlement

        return has_entitlement(self)

    def can_access_premium_features(self):
        from .entitlements import has_entitlement

        return has_entitlement(self)
    

class ResourceReservation(models.Model):
    """Durable operation journal; active leases count against the allowance."""

    owner = models.ForeignKey(AuthUser, on_delete=models.PROTECT, related_name="resource_reservations")
    subscription = models.ForeignKey(Subscription, on_delete=models.PROTECT, null=True)
    token = models.ForeignKey("api_tokens.UserWBToken", on_delete=models.SET_NULL, null=True)
    resource = models.CharField(max_length=40)
    operation_key = models.CharField(max_length=128)
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    state = models.CharField(max_length=16, default="reserved")
    cost_kopecks = models.PositiveIntegerField(default=0)
    budget_month = models.DateField()
    expires_at = models.DateTimeField()
    elapsed_ms = models.PositiveIntegerField(default=0)
    outcome = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "resource", "operation_key"], name="unique_resource_operation")]
        indexes = [models.Index(fields=["owner", "resource", "period_start", "state"])]


class ExternalBudget(models.Model):
    month = models.DateField(unique=True)
    committed_kopecks = models.PositiveBigIntegerField(default=0)
    reserved_kopecks = models.PositiveBigIntegerField(default=0)


class ProductJourneyEvent(models.Model):
    user = models.ForeignKey(AuthUser, on_delete=models.CASCADE, null=True, blank=True)
    workspace = models.ForeignKey('workspaces.Workspace', on_delete=models.CASCADE, null=True, blank=True)
    event = models.CharField(max_length=40)
    day = models.DateField()
    first_seen_at = models.DateTimeField(auto_now_add=True)
    is_demo = models.BooleanField(default=False)
    source = models.CharField(max_length=8, default="client")
    visit_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'workspace', 'event', 'day'], name='unique_daily_journey_event'),
            models.UniqueConstraint(fields=['visit_hash', 'event', 'day'], condition=models.Q(user__isnull=True) & ~models.Q(visit_hash=""), name='unique_public_journey_event'),
            models.UniqueConstraint(fields=['user', 'event', 'day'], condition=models.Q(user__isnull=False, workspace__isnull=True), name='unique_account_journey_event'),
        ]


class WebVitalSample(models.Model):
    sample_id = models.CharField(max_length=96)
    metric = models.CharField(max_length=3, choices=[('LCP','LCP'),('INP','INP'),('CLS','CLS')])
    value = models.FloatField()
    device = models.CharField(max_length=7, choices=[('mobile','mobile'),('desktop','desktop')])
    day = models.DateField(db_index=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['sample_id','metric'], name='unique_web_vital_sample')]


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
            models.Index(fields=['is_human', 'last_activity']),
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
