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
        
        # ✅ Сохраняем источник трафика в БД для всех — и анонимов, и авторизованных
        if not self._should_skip(request):
            self._save_traffic_source(request)
        
        return response
    
    def _should_skip(self, request):
        ip = request.session.get('ip_address') or self._get_client_ip(request)
        ua = request.session.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')

        if ip == "127.0.0.1":
            return True
        if ua.lower().startswith("curl/"):
            return True
        return False
    
    def _collect_tracking_data(self, request):
        """Сбор данных для трекинга"""
        data = {}
        
        # UTM-параметры
        utm_params = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content']
        for param in utm_params:
            value = request.GET.get(param)
            if value:
                data[param] = value
                # Логируем UTM-параметры (опционально)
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
        """Сохранение данных о трафике в БД для анонимных и авторизованных"""
        try:
            if self._should_skip(request):
                return
        
            session_key = request.session.session_key
            if not session_key:
                return
            
            visitor_id = request.session.get('visitor_id')
            user_field = request.user if request.user.is_authenticated else None
            
            # Пытаемся найти существующую запись по session_key
            traffic_source, created = TrafficSource.objects.get_or_create(
                session_key=session_key,
                defaults={
                    "user": user_field,
                    "visitor_id": visitor_id,
                    "utm_source": request.session.get('utm_source'),
                    "utm_medium": request.session.get('utm_medium'),
                    "utm_campaign": request.session.get('utm_campaign'),
                    "utm_term": request.session.get('utm_term'),
                    "utm_content": request.session.get('utm_content'),
                    "referer": request.session.get('referer'),
                    "landing_page": request.session.get('initial_landing_page', request.build_absolute_uri()),
                    "ip_address": request.session.get('ip_address'),
                    "user_agent": request.session.get('user_agent'),
                }
            )
            
            # Если запись уже была, то:
            updated = False

            # 1) Привязываем пользователя, когда он залогинится
            if user_field and traffic_source.user is None:
                traffic_source.user = user_field
                updated = True

            # 2) Обновляем last_activity (логично вести последнюю активность)
            traffic_source.last_activity = timezone.now()
            updated = True

            if updated and not created:
                traffic_source.save()
        
        except Exception as e:
            print(f"Error saving traffic source: {e}")
