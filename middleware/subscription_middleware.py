from django.shortcuts import redirect
from django.contrib import messages

class SubscriptionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        # URL, которые требуют подписки
        self.subscription_required_urls = [
            '/api-tokens/',
            '/statistics/',
            '/rabochka/',
            '/stocks_orders_report/',
            '/check_task_status/',
            '/clear_task_session/', 
        ]

    def __call__(self, request):
        response = self.get_response(request)
        
        if request.user.is_authenticated:
            # Проверяем, требует ли текущий URL подписки
            requires_subscription = any(
                request.path.startswith(url) for url in self.subscription_required_urls
            )
            
            if requires_subscription and not (
                request.user.has_active_subscription() or 
                request.user.subscription_plan not in ['free', 'expired']
            ):
                messages.error(request, 'Для доступа к этому разделу требуется активная подписка.')
                return redirect('payments:subscription_plans')
        
        return response