from celery import shared_task
from django.utils import timezone
from accounts.models import UserProfile, Subscription

# @shared_task
def check_expired_subscriptions():
    """Проверяет истекшие подписки"""
    now = timezone.now()
    
    # Истекшие подписки
    expired_subscriptions = Subscription.objects.filter(
        end_date__lte=now,
        is_active=True
    )
    
    for subscription in expired_subscriptions:
        subscription.is_active = False
        subscription.save()
        
        # Обновляем профиль пользователя
        profile = subscription.user.profile
        profile.subscription_plan = 'expired'
        profile.save()

# @shared_task
def deactivate_expired_users():
    """Деактивирует пользователей с истекшей подпиской"""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    
    now = timezone.now()
    
    # Находим пользователей с истекшей подпиской
    expired_profiles = UserProfile.objects.filter(
        subscription_end__lte=now,
        subscription_plan__in=['beginner', 'advanced']
    )
    
    for profile in expired_profiles:
        profile.subscription_plan = 'expired'
        profile.is_active = False  # или True, если хотите оставить доступ
        profile.save()