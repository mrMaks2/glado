import uuid
from django.utils import timezone
from django.contrib.sessions.models import Session
from accounts.models import TrafficSource
from urllib.parse import urlparse, parse_qs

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

        # Текущий URL
        current_url = request.build_absolute_uri()

        # Сохраняем landing page для первого визита
        if not request.session.get('initial_landing_page'):
            request.session['initial_landing_page'] = current_url

            # ✅ Если первая страница входа похожа на
            # http://www.glado.systems/?yclid=... → считаем Яндекс Директ
            if self._is_yandex_direct(current_url):
                # Проставляем UTM, если их ещё нет
                request.session.setdefault('utm_source', 'yandex')
                request.session.setdefault('utm_medium', 'cpc')
                request.session.setdefault('utm_campaign', 'yandex_direct')

        response = self.get_response(request)

        # ✅ Сохраняем источник трафика в БД для всех — и анонимов, и авторизованных,
        # но игнорируем localhost и curl
        if not self._should_skip(request):
            self._save_traffic_source(request)

        return response
    
    def _should_skip(self, request):
        """Отбрасываем локальные и curl-запросы, чтобы они вообще не попадали в БД."""
        ip = request.session.get('ip_address') or self._get_client_ip(request)
        ua = request.session.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')

        if ip == "127.0.0.1":
            return True
        if ua.lower().startswith("curl/"):
            return True
        return False
    
    def _is_yandex_direct(self, url: str) -> bool:
        """
        Определяем, что визит пришёл с РК в Яндекс Директ:
        - домен glado.systems / www.glado.systems
        - в query есть параметр yclid
        Примеры:
            http://www.glado.systems/?yclid=...
            http://www.glado.systems/?yclid=...&ybaip=1
        """
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()

            if "glado.systems" not in host:
                return False

            query = parse_qs(parsed.query or "")
            if "yclid" in query:
                return True

            return False
        except Exception:
            return False
    
    def _collect_tracking_data(self, request):
        """Сбор данных для трекинга"""
        data = {}

        # UTM-параметры из URL (если есть)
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
        """
        Сохранение данных о трафике в БД для анонимных и авторизованных.

        При разных сессиях, но одинаковых ip + user_agent считаем, что это один и тот же пользователь.
        """
        try:
            if self._should_skip(request):
                return

            session_key = request.session.session_key
            if not session_key:
                return

            # Текущие данные
            ip_address = request.session.get('ip_address') or self._get_client_ip(request)
            user_agent = request.session.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')
            visitor_id = request.session.get('visitor_id')
            user_field = request.user if request.user.is_authenticated else None

            # Ищем уже существующую запись по ip + user_agent
            qs = TrafficSource.objects.filter(
                ip_address=ip_address,
                user_agent=user_agent,
            )

            traffic_source = None

            # Если пользователь авторизован — сначала ищем запись с этим user
            if user_field:
                traffic_source = qs.filter(user=user_field).first()

            # Если не нашли (или пользователь анонимный) — берём любую запись по ip+ua
            if not traffic_source:
                traffic_source = qs.first()

            created = False

            # Если ничего не нашли — создаем новую запись
            if not traffic_source:
                traffic_source = TrafficSource.objects.create(
                    user=user_field,
                    visitor_id=visitor_id,
                    session_key=session_key,
                    utm_source=request.session.get('utm_source'),
                    utm_medium=request.session.get('utm_medium'),
                    utm_campaign=request.session.get('utm_campaign'),
                    utm_term=request.session.get('utm_term'),
                    utm_content=request.session.get('utm_content'),
                    referer=request.session.get('referer'),
                    landing_page=request.session.get(
                        'initial_landing_page',
                        request.build_absolute_uri()
                    ),
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                created = True
            else:
                # Обновляем существующую запись
                updated = False

                # Привязываем пользователя, если он появился
                if user_field and traffic_source.user is None:
                    traffic_source.user = user_field
                    updated = True

                # Обновляем session_key (последняя активная сессия)
                if traffic_source.session_key != session_key:
                    traffic_source.session_key = session_key
                    updated = True

                # UTM/landing/referer — по умолчанию считаем первым источником.
                # Если хочешь всегда перезаписывать, можно убрать проверки "if not ...".
                if not traffic_source.utm_source and request.session.get('utm_source'):
                    traffic_source.utm_source = request.session.get('utm_source')
                    updated = True
                if not traffic_source.utm_medium and request.session.get('utm_medium'):
                    traffic_source.utm_medium = request.session.get('utm_medium')
                    updated = True
                if not traffic_source.utm_campaign and request.session.get('utm_campaign'):
                    traffic_source.utm_campaign = request.session.get('utm_campaign')
                    updated = True
                if not traffic_source.utm_term and request.session.get('utm_term'):
                    traffic_source.utm_term = request.session.get('utm_term')
                    updated = True
                if not traffic_source.utm_content and request.session.get('utm_content'):
                    traffic_source.utm_content = request.session.get('utm_content')
                    updated = True
                if not traffic_source.referer and request.session.get('referer'):
                    traffic_source.referer = request.session.get('referer')
                    updated = True
                if not traffic_source.landing_page and request.session.get('initial_landing_page'):
                    traffic_source.landing_page = request.session.get('initial_landing_page')
                    updated = True

                # Обновляем last_activity всегда
                traffic_source.last_activity = timezone.now()
                updated = True

                if updated:
                    traffic_source.save()

        except Exception as e:
            print(f"Error saving traffic source: {e}")
