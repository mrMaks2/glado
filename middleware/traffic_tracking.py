import uuid
from django.utils import timezone
from django.contrib.sessions.models import Session
from accounts.models import TrafficSource

class TrafficTrackingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Создаем сессию если ее нет
        if not request.session.session_key:
            request.session.create()
        
        # Собираем данные для трекинга
        tracking_data = self._collect_tracking_data(request)
        
        # Сохраняем в сессию
        for key, value in tracking_data.items():
            if value:
                request.session[key] = value
        
        # Сохраняем landing page для первого визита
        if not request.session.get('initial_landing_page'):
            request.session['initial_landing_page'] = request.build_absolute_uri()
        
        response = self.get_response(request)
        
        # Сохраняем в БД при аутентификации
        if request.user.is_authenticated:
            self._save_traffic_source(request)
        
        return response
    
    def _collect_tracking_data(self, request):
        """Сбор данных для трекинга"""
        data = {}
        
        # UTM-параметры
        utm_params = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content']
        for param in utm_params:
            value = request.GET.get(param)
            if value:
                data[param] = value
                # Логируем UTM-параметры
                print(f"UTM {param}: {value}")
        
        # Referer
        referer = request.META.get('HTTP_REFERER')
        if referer and not referer.startswith(request.build_absolute_uri('/')):
            data['referer'] = referer
            print(f"Referer: {referer}")
        
        # Технические данные
        data['ip_address'] = self._get_client_ip(request)
        data['user_agent'] = request.META.get('HTTP_USER_AGENT', '')
        
        # Visitor ID для анонимных пользователей
        if not request.session.get('visitor_id'):
            request.session['visitor_id'] = str(uuid.uuid4())
        
        return data
    
    def _get_client_ip(self, request):
        """Получение IP адреса клиента"""
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip
    
    def _save_traffic_source(self, request):
        """Сохранение данных о трафике в БД"""
        try:
            # Для анонимных пользователей используем visitor_id
            user_field = request.user if request.user.is_authenticated else None
            session_key = request.session.session_key
            visitor_id = request.session.get('visitor_id')
            
            # Проверяем, не сохраняли ли уже для этой сессии
            if not TrafficSource.objects.filter(
                session_key=session_key
            ).exists():
                
                TrafficSource.objects.create(
                    user=user_field,  # Может быть None для анонимных
                    session_key=session_key,
                    visitor_id=visitor_id,  # Добавить это поле в модель
                    utm_source=request.session.get('utm_source'),
                    utm_medium=request.session.get('utm_medium'),
                    utm_campaign=request.session.get('utm_campaign'),
                    utm_term=request.session.get('utm_term'),
                    utm_content=request.session.get('utm_content'),
                    referer=request.session.get('referer'),
                    landing_page=request.session.get('initial_landing_page', request.build_absolute_uri()),
                    ip_address=request.session.get('ip_address'),
                    user_agent=request.session.get('user_agent'),
                )
                
        except Exception as e:
            print(f"Error saving traffic source: {e}")