"""Only fixed WB sandbox endpoints. No environment proxies, redirects or retries of writes."""
import base64
import json
import re
import threading
import time

import requests


class SandboxError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


CONTENT = "https://content-api-sandbox.wildberries.ru"
PRICES = "https://discounts-prices-api-sandbox.wildberries.ru"
FEEDBACK = "https://feedbacks-api-sandbox.wildberries.ru"

MARKET = "https://marketplace-api-sandbox.wildberries.ru"
ADVERT = "https://advert-api-sandbox.wildberries.ru"

ENDPOINTS = {
    "offices": ("GET", MARKET + "/api/v3/offices"),
    "warehouses": ("GET", MARKET + "/api/v3/warehouses"),
    "create_warehouse": ("POST", MARKET + "/api/v3/warehouses"),
    "stock": ("POST", MARKET + "/api/v3/stocks/{warehouse}"),
    "set_stock": ("PUT", MARKET + "/api/v3/stocks/{warehouse}"),
    "make_orders": ("POST", MARKET + "/api/v3/test/fbs/orders/make"),
    "new_orders": ("GET", MARKET + "/api/v3/orders/new"),
    "order_status": ("POST", MARKET + "/api/v3/orders/status"),
    "decline": ("PATCH", MARKET + "/api/v3/test/fbs/orders/{order}/decline"),
    "supply": ("POST", MARKET + "/api/v3/supplies"),
    "add_orders": ("PATCH", MARKET + "/api/marketplace/v3/supplies/{supply}/orders"),
    "dispatch": ("PATCH", MARKET + "/api/v3/supplies/{supply}/deliver"),
    "close": ("PATCH", MARKET + "/api/v3/test/fbs/supplies/{supply}/close"),
    "deliver": ("PATCH", MARKET + "/api/v3/test/fbs/orders/{order}/deliver"),
    "receive": ("PATCH", MARKET + "/api/v3/test/fbs/orders/{order}/receive"),
    "reject": ("PATCH", MARKET + "/api/v3/test/fbs/orders/{order}/reject"),
    "answer": ("POST", FEEDBACK + "/api/v1/feedbacks/answer"),
    "feedback": ("GET", FEEDBACK + "/api/v1/feedback"),
    "campaigns": ("GET", ADVERT + "/adv/v1/promotion/count"),
    "adverts": ("GET", ADVERT + "/api/advert/v3/adverts"),
    "advert_list": ("GET", ADVERT + "/api/advert/v2/adverts"),
    "ads_ping": ("GET", ADVERT + "/ping"),
    "ad_balance": ("GET", ADVERT + "/adv/v1/balance"),
    "cards": ("POST", CONTENT + "/content/v2/get/cards/list"),
    "limits": ("GET", CONTENT + "/content/v2/cards/limits"),
    "barcodes": ("POST", CONTENT + "/content/v2/barcodes"),
    "create": ("POST", CONTENT + "/content/v2/cards/upload"),
    "prices": ("GET", PRICES + "/api/v2/list/goods/filter"),
    "prices_by_id": ("POST", PRICES + "/api/v2/list/goods/filter"),
    "set_prices": ("POST", PRICES + "/api/v2/upload/task"),
    "reviews": ("GET", FEEDBACK + "/api/v1/feedbacks"),
    "make_reviews": ("POST", FEEDBACK + "/api/v1/test/make/feedbacks/batch"),
}
_lock = threading.Lock()
_next = {}


def test_claims(value):
    """Check type before any I/O. Only WB can confirm the credential itself."""
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", value, re.ASCII):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(value.split(".")[1] + "==="))
        if (not isinstance(data, dict) or data.get("acc") != 2 or data.get("t") is not True
                or data.get("iss") == "glado-wb-simulator" or type(data.get("exp")) is not int):
            raise ValueError
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise SandboxError("Для песочницы нужен тестовый токен WB.", 400) from None
    if data["exp"] <= time.time():
        raise SandboxError("Срок действия тестового токена истёк.", 400)
    return data


def _pace(url):
    host = url.split("/")[2]
    with _lock:
        now = time.monotonic()
        slot = max(now, _next.get(host, now))
        _next[host] = slot + 1.1
    if slot > now:
        time.sleep(slot - now)


class SandboxClient:
    def __init__(self, token):
        test_claims(token)
        self._token = token

    def call(self, operation, *, params=None, body=None, key=None):
        method, url = ENDPOINTS[operation]
        if "{" in url:
            pattern = r"WB-GI-SAND-[0-9]{1,20}" if "{supply}" in url else r"[1-9][0-9]{0,18}"
            if not re.fullmatch(pattern, str(key)):
                raise SandboxError("Неверный идентификатор песочницы.", 400)
            url = url.format(supply=key, warehouse=key, order=key)
        safe = method == "GET" or operation in ("cards", "prices_by_id", "stock", "order_status")
        for attempt in range(3 if safe else 1):
            _pace(url)
            response = self._send(method, url, params, body)
            with _lock:
                host = url.split("/")[2]
                _next[host] = max(_next.get(host, 0), time.monotonic() + 1.25)
            if response.status_code != 429 or not safe or attempt == 2:
                break
            wait = response.headers.get("X-Ratelimit-Retry") or response.headers.get("Retry-After")
            seconds = int(wait) if wait and wait.isdigit() else 2 ** (attempt + 1)
            if seconds > 15:
                break
            time.sleep(seconds)
        return self._result(operation, response)

    def _send(self, method, url, params, body):
        test_claims(self._token)
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.request(
                    method, url, params=params, json=body,
                    headers={"Authorization": "Bearer " + self._token, "Accept": "application/json"},
                    allow_redirects=False, timeout=(6, 30),
                )
        except requests.RequestException:
            raise SandboxError("Нет ответа от песочницы WB. Обновите данные перед повтором.") from None
        return response

    @staticmethod
    def _result(operation, response):
        status = response.status_code
        if status == 204 and operation in {"answer", "set_stock", "make_orders", "decline", "add_orders",
                                            "dispatch", "close", "deliver", "receive", "reject"}:
            return {}
        if status != 200 and not (status == 201 and operation in {"create_warehouse", "supply", "make_orders"}):
            hint = {401: "Проверьте тестовый токен.", 403: "Нет доступа к методу.",
                    429: "Подождите перед повторным запросом."}.get(status, "")
            raise SandboxError(f"Песочница WB · {operation} · HTTP {status}. {hint}".strip(),
                               status if status in (400, 403, 429) else 502)
        try:
            data = response.json()
        except ValueError:
            raise SandboxError("Песочница WB вернула некорректный JSON.") from None
        if operation in ("offices", "warehouses") and isinstance(data, list):
            return data
        if not isinstance(data, dict) or data.get("error"):
            raise SandboxError(f"Песочница WB отклонила запрос · {operation}.")
        return data


# Translate only the specific read methods that our regular tools need.
_READS = {
    ("POST", "https://content-api.wildberries.ru/content/v2/get/cards/list"): "cards",
    ("GET", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"): "prices",
    ("POST", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"): "prices_by_id",
    ("GET", "https://feedbacks-api.wildberries.ru/api/v1/feedbacks"): "reviews",
}


def sandbox_read(method, url, token, *, params=None, body=None):
    operation = _READS.get((method.upper(), url))
    if not operation:
        raise SandboxError("Это действие недоступно в песочнице WB.", 403)
    return SandboxClient(token).call(operation, params=params, body=body)
