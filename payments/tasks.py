from celery import shared_task
from django.utils import timezone
from django.db import transaction
from django.core.exceptions import ObjectDoesNotExist
from accounts.models import UserProfile, Subscription

@shared_task
def check_expired_subscriptions():
    """Проверяет истекшие подписки"""
    now = timezone.now()
    
    # Истекшие подписки
    expired_subscriptions = Subscription.objects.filter(
        end_date__lte=now,
        is_active=True
    ).select_related('user__profile')
    
    subscriptions_to_update = []
    profiles_to_update = []
    
    for subscription in expired_subscriptions:
        subscription.is_active = False
        subscriptions_to_update.append(subscription)
        
        # Обновляем профиль пользователя
        try:
            profile = subscription.user.profile
            profile.subscription_plan = 'expired'
            profiles_to_update.append(profile)
        except ObjectDoesNotExist:
            # Логируем отсутствие профиля, но продолжаем выполнение
            continue
    
    # Массовое обновление в транзакции
    with transaction.atomic():
        if subscriptions_to_update:
            Subscription.objects.bulk_update(subscriptions_to_update, ['is_active'])
        if profiles_to_update:
            UserProfile.objects.bulk_update(profiles_to_update, ['subscription_plan'])

@shared_task
def deactivate_expired_users():
    """Деактивирует пользователей с истекшей подпиской"""
    
    now = timezone.now()
    
    # Находим пользователей с истекшей подпиской
    expired_profiles = UserProfile.objects.filter(
        subscription_end__lte=now,
        subscription_plan__in=['beginner', 'advanced']
    )
    
    # Массовое обновление
    expired_profiles.update(
        subscription_plan='expired'
    )