# Используется в base.html, rabochka_list.html, statistics_list.html, api_token_register.html

from django import template

register = template.Library()

@register.filter
def has_active_subscription(user):
    """Проверяет наличие активной подписки у пользователя"""
    if not user or not user.is_authenticated:
        return False
    
    # Проверяем различные способы определения подписки
    if hasattr(user, 'subscription') and user.subscription:
        return user.subscription.is_active
    
    if hasattr(user, 'has_active_subscription'):
        return user.has_active_subscription()
    
    if hasattr(user, 'is_premium'):
        return user.is_premium
    
    # Проверяем через профиль пользователя
    if hasattr(user, 'profile') and user.profile:
        if hasattr(user.profile, 'has_active_subscription'):
            return user.profile.has_active_subscription()
        if hasattr(user.profile, 'subscription_plan'):
            return user.profile.subscription_plan not in ['free', 'expired', None]
    
    return False

@register.filter
def can_access_premium(user):
    """Проверяет доступ пользователя к премиум функциям"""
    if not user or not user.is_authenticated:
        print(f"DEBUG: User not authenticated or None")
        return False
    
    print(f"DEBUG: Checking premium access for user: {user.username}")
    
    # Способ 1: Прямая проверка метода
    if hasattr(user, 'can_access_premium_features'):
        result = user.can_access_premium_features()
        print(f"DEBUG: Using can_access_premium_features - Result: {result}")
        return result
    
    # Способ 2: Проверка активной подписки
    if hasattr(user, 'has_active_subscription'):
        result = user.has_active_subscription()
        print(f"DEBUG: Using has_active_subscription - Result: {result}")
        return result
    
    # Способ 3: Проверка через subscription
    if hasattr(user, 'subscription') and user.subscription:
        result = user.subscription.is_active
        print(f"DEBUG: Using user.subscription.is_active - Result: {result}")
        return result
    
    # Способ 4: Проверка через профиль
    if hasattr(user, 'profile') and user.profile:
        print(f"DEBUG: Checking profile for user {user.username}")
        
        if hasattr(user.profile, 'has_active_subscription'):
            result = user.profile.has_active_subscription()
            print(f"DEBUG: Using profile.has_active_subscription - Result: {result}")
            return result
        
        if hasattr(user.profile, 'subscription_plan'):
            plan = user.profile.subscription_plan
            result = plan not in ['free', 'expired', None, '']
            print(f"DEBUG: Using profile.subscription_plan: {plan} - Result: {result}")
            return result
        
        if hasattr(user.profile, 'is_premium'):
            result = user.profile.is_premium
            print(f"DEBUG: Using profile.is_premium - Result: {result}")
            return result
    
    # Способ 5: Проверка атрибутов пользователя
    if hasattr(user, 'subscription_plan'):
        plan = user.subscription_plan
        result = plan not in ['free', 'expired', None, '']
        print(f"DEBUG: Using user.subscription_plan: {plan} - Result: {result}")
        return result
    
    if hasattr(user, 'is_premium'):
        result = user.is_premium
        print(f"DEBUG: Using user.is_premium - Result: {result}")
        return result
    
    print(f"DEBUG: No premium access method found for user {user.username}")
    print(f"DEBUG: User attributes: {[attr for attr in dir(user) if not attr.startswith('_')]}")
    
    # Если есть профиль, выведем его атрибуты
    if hasattr(user, 'profile'):
        print(f"DEBUG: Profile attributes: {[attr for attr in dir(user.profile) if not attr.startswith('_')]}")
    
    return False


@register.filter
def requires_subscription(user):
    """Проверяет, требуется ли пользователю подписка"""
    return not can_access_premium(user)