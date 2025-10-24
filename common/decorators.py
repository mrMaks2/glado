from django.shortcuts import redirect
from django.contrib.auth import get_user_model
from django.contrib import messages

def subscription_required(view_func):
    """Декоратор для проверки подписки"""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        
        # Получаем модель пользователя динамически
        User = get_user_model()
        
        try:
            user = User.objects.get(id=request.user.id)
        except User.DoesNotExist:
            messages.error(request, 'Пользователь не найден.')
            return redirect('accounts:login')
        
        # Проверяем наличие активной подписки
        if not user.has_active_subscription():
            messages.error(request, 'Для доступа к статистике требуется активная подписка.')
            return redirect('payments:subscription_plans')
        
        return view_func(request, *args, **kwargs)
    return wrapper