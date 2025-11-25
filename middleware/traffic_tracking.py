import re
import uuid
from urllib.parse import urlparse, parse_qs

from django.utils import timezone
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

        # Текущий URL
        current_url = request.build_absolute_uri()

        # Сохраняем landing page для первого визита
        if not request.session.get('initial_landing_page'):
            request.session['initial_landing_page'] = current_url

            # Если первая страница входа похожа на Я.Директ — проставляем UTM
            if self._is_yandex_direct(current_url):
                request.session.setdefault('utm_source', 'yandex')
                request.session.setdefault('utm_medium', 'cpc')
                request.session.setdefault('utm_campaign', 'yandex_direct')

        response = self.get_response(request)

        # Сохраняем источник трафика (анонимы и авторизованные),
        # но игнорируем localhost, curl и "роботовые" landing page
        if not self._should_skip(request):
            self._save_traffic_source(request)

        return response

    # ---------- Фильтры / определение типов визитов ----------

    def _should_skip(self, request):
        """
        Решаем, нужно ли полностью игнорировать визит:
        - локальный IP 127.0.0.1
        - User-Agent, начинающийся с curl/
        - landing page = robots.txt / sitemap.xml / yandex_*.html / google*.html
        - User-Agent содержит подозрительные фразы
        - User-Agent содержит Ubuntu / Linux
        - Целевая страница входа или реферер — IP-адрес вместо домена
        - Проверяем на iframe-yang.yandex и YaBrowser в User-Agent для Яндекс Метрики
        """
        ip = request.session.get('ip_address') or self._get_client_ip(request)
        ua = request.session.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')
        referer = request.session.get('referer')

        # 1) локалхост
        if ip == "127.0.0.1":
            return True

        # 2) curl
        if ua.lower().startswith("curl/"):
            return True

        # 3) явно "роботовые" страницы как landing page
        initial_lp = request.session.get('initial_landing_page')
        if initial_lp and self._is_bot_landing(initial_lp):
            return True

        # 4) Проверка на подозрительные фразы в User-Agent
        if self._has_suspicious_user_agent(ua):
            return True

        # 5) Проверка на Ubuntu / Linux в User-Agent
        if self._has_linux_or_ubuntu(ua):
            return True

        # 6) Проверка на IP в реферере или целевой странице
        if self._has_ip_in_url(referer) or self._has_ip_in_url(initial_lp):
            return True

        # 7) Яндекс Метрика - iframe-yang.yandex и YaBrowser в User-Agent
        if self._is_yandex_metrix_iframe(request):
            return False

        return False
    
    def _is_yandex_metrix_iframe(self, request) -> bool:
        """Проверка на iframe-yang.yandex с YaBrowser в User-Agent"""
        referer = request.session.get('referer')
        ua = request.session.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')

        # Проверяем, что referer это iframe-yang.yandex
        if referer and "iframe-yang.yandex" in referer:
            # Проверяем, что User-Agent содержит YaBrowser
            if "YaBrowser" in ua:
                return True

        return False

    def _has_linux_or_ubuntu(self, ua: str) -> bool:
        """Проверка на наличие Linux или Ubuntu в User-Agent"""
        if "ubuntu" in ua.lower() or "linux" in ua.lower():
            return True
        return False

    def _is_yandex_direct(self, url: str) -> bool:
        """
        Определяем Яндекс Директ по landing page:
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
        
    def _has_suspicious_user_agent(self, ua: str) -> bool:
        """Проверка на подозрительные фразы в User-Agent"""
        suspicious_phrases = [
            "YandexMetrika",
            "bots",
            "YaDirectFetcher",
            "HTTP Client",
            "CVE-2023-20198",
            "Google-AdWords-Express",
            "Ubuntu",
            "Linux",
            "AHC",
            "bing.com",
            "bingbot",
        ]
        for phrase in suspicious_phrases:
            if phrase.lower() in ua.lower():
                return True
        return False
    
    def _has_ip_in_url(self, url: str) -> bool:
        """Проверка, содержит ли URL IP-адрес вместо домена"""
        try:
            parsed = urlparse(url)
            if parsed.hostname:
                # Проверяем, не является ли hostname IP-адресом
                return self._is_ip_address(parsed.hostname)
            return False
        except Exception:
            return False
        
    def _is_ip_address(self, hostname: str) -> bool:
        """Проверка, является ли строка IP-адресом"""
        # Регулярное выражение для проверки IPv4 адреса
        ip_regex = r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}$"
        return bool(re.match(ip_regex, hostname))

    def _is_bot_landing(self, url: str) -> bool:
        """
        Явно служебные URL, по которым ходят роботы/проверки:
        - /robots.txt
        - /sitemap.xml
        - /yandex_*.html
        - /google*.html
        """
        try:
            parsed = urlparse(url)
            path = (parsed.path or "").lower().strip('/')  # убираем ведущий/замыкающий /

            if not path:
                return False

            # robots.txt / sitemap.xml
            if path in ("robots.txt", "sitemap.xml"):
                return True

            # yandex_6ce16b4a35f4d662.html и т.п.
            if path.startswith("yandex_") and path.endswith(".html"):
                return True

            # google9553205ad399b767.html и подобные
            if path.startswith("google") and path.endswith(".html"):
                return True

            return False
        except Exception:
            return False

    # ---------- Сбор техданных ----------

    def _collect_tracking_data(self, request):
        """Сбор данных для трекинга"""
        data = {}

        # UTM-параметры из URL
        utm_params = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content']
        for param in utm_params:
            value = request.GET.get(param)
            if value:
                data[param] = value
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

    # ---------- Сохранение в БД ----------

    def _save_traffic_source(self, request):
        """
        Сохранение данных о трафике в БД для анонимных и авторизованных.

        При разных сессиях, но одинаковых ip + user_agent считаем, что это один и тот же пользователь.
        """
        try:
            session_key = request.session.session_key
            if not session_key:
                return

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

            # Если пользователь авторизован — сначала ищем запись с этим пользователем
            if user_field:
                traffic_source = qs.filter(user=user_field).first()

            # Если не нашли (или аноним) — берём любую запись по ip+ua
            if not traffic_source:
                traffic_source = qs.first()

            # Если ничего не нашли — создаем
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
            else:
                updated = False

                # Привязываем пользователя, если он появился
                if user_field and traffic_source.user is None:
                    traffic_source.user = user_field
                    updated = True

                # Обновляем session_key (последняя активная сессия)
                if traffic_source.session_key != session_key:
                    traffic_source.session_key = session_key
                    updated = True

                # UTM и прочие — считаем "первым" источником,
                # поэтому заполняем только если были пустые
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

                # last_activity обновляем всегда
                traffic_source.last_activity = timezone.now()
                updated = True

                if updated:
                    traffic_source.save()

        except Exception as e:
            print(f"Error saving traffic source: {e}")
