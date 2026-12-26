"""Explicit transport seam: real WB by default, isolated simulator when enabled."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
import json
import base64
from urllib.parse import urlsplit, urlunsplit

WB_HOSTS = frozenset({
    "common-api.wildberries.ru", "content-api.wildberries.ru",
    "discounts-prices-api.wildberries.ru", "advert-api.wildberries.ru",
    "statistics-api.wildberries.ru", "seller-analytics-api.wildberries.ru",
    "feedbacks-api.wildberries.ru", "card.wb.ru", "search.wb.ru",
    "www.wildberries.ru",
})


MANUAL_STOREFRONT_QUEUE = "wb-manual"


def manual_storefront_enabled():
    """Only the opted-in local demo can dispatch a public, tokenless visit."""
    return (
        os.getenv("GLADO_MANUAL_WB_STOREFRONT") == "1"
        and os.getenv("DJANGO_SETTINGS_MODULE") == "wb_simulator.settings"
        and os.getenv("GLADO_PRODUCTION") != "1"
        and simulator_url() == "http://wb-simulator:8099"
    )


def seller_page_url(seller_id):
    value = str(seller_id)
    if not (value.isascii() and value.isdigit() and len(value) <= 30 and not value.startswith("0")):
        raise ValueError("Укажите положительный ID кабинета WB из 1–30 цифр без начальных нулей")
    return f"https://www.wildberries.ru/seller/{value}"


WRITE_EFFECTS = {
    "https://advert-api.wildberries.ru/adv/v0/start": "resume",
    "https://advert-api.wildberries.ru/adv/v0/pause": "pause",
    "https://advert-api.wildberries.ru/api/advert/v1/bids": "bid",
    "https://content-api.wildberries.ru/content/v2/cards/update": "card_text",
    "https://content-api.wildberries.ru/content/v3/media/save": "photo_order",
    "https://content-api.wildberries.ru/content/v3/media/file": "media_upload",
    "https://discounts-prices-api.wildberries.ru/api/v2/upload/task": "price",
    "https://feedbacks-api.wildberries.ru/api/v1/feedbacks/answer": "reply",
}
EFFECT_NAMES = frozenset(WRITE_EFFECTS.values()) | {"price_rollback", "joint_plan", "ab_change", "ab_restore"}
_operation = ContextVar("wb_operation", default=None)


@contextmanager
def wb_operation(name):
    if name not in EFFECT_NAMES:
        raise ValueError("Неизвестная операция WB")
    marker = _operation.set(name)
    try:
        yield
    finally:
        _operation.reset(marker)


def write_effect(url):
    endpoint = urlsplit(url)._replace(query="", fragment="").geturl()
    effect = WRITE_EFFECTS.get(endpoint)
    context = _operation.get()
    if effect == "price" and context == "price_rollback":
        return context
    if effect in {"media_upload", "photo_order"} and context in {"ab_change", "ab_restore"}:
        return context
    return effect


def wb_access(*, write=False, effect=None):
    # Local fixtures are opt-in. An explicit emergency stop wins even there.
    simulated = bool(simulator_url())
    def enabled(name):
        return os.getenv(name, "true" if simulated else "false").strip().lower() == "true"
    if not enabled("GLADO_WB_READ"):
        return False
    if not write and effect is None:
        return True
    if not enabled("GLADO_WB_WRITE"):
        return False
    if _operation.get() == "joint_plan" and not enabled("GLADO_WB_WRITE_JOINT_PLAN"):
        return False
    if effect is None:
        return any(enabled("GLADO_WB_WRITE_" + name.upper()) for name in EFFECT_NAMES)
    return effect in EFFECT_NAMES and enabled("GLADO_WB_WRITE_" + effect.upper())


def require_effect(effect):
    if not wb_access(effect=effect):
        raise ValueError("Эта операция записи в WB отключена")


def simulator_url():
    base = os.getenv("WB_SIMULATOR_URL", "").rstrip("/")
    if not base:
        return ""
    if os.getenv("GLADO_PRODUCTION") == "1":
        raise ValueError("WB simulator is forbidden in production")
    parsed = urlsplit(base)
    allowed = os.getenv("WB_SIMULATOR_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,wb-simulator").split(",")
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in allowed
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"}):
        raise ValueError("Invalid or unapproved WB_SIMULATOR_URL")
    return base


def wb_transport_url(url, token_value=""):
    if token_value:
        from api_tokens.security import ensure_operational_token_value

        token_value = ensure_operational_token_value(token_value)
    if os.getenv("DJANGO_SETTINGS_MODULE") == "wb_sandbox.settings":
        raise ValueError("В песочнице доступен только отдельный клиент WB.")
    base = simulator_url()
    parsed = urlsplit(url)
    effect = write_effect(url)
    if effect:
        require_effect(effect)
    if url.startswith("https://www.wildberries.ru/seller/") and not token_value:
        from .wb_dom_access import claim_storefront
        if claim_storefront(url):
            return url
    if base:
        if token_value and not wb_access():
            raise ValueError("Обращение к WB приостановлено")
        # Simulator controllers and their signing fixtures are absent from the
        # production image. Import only in an explicitly isolated environment.
        from wb_simulator.tokens import decode_simulator_token
        if token_value:
            # Real credentials must never be sent to the test server.
            decode_simulator_token(token_value, check_expiry=False)
        if parsed.hostname not in WB_HOSTS:
            raise ValueError("Simulator mode refuses an unknown WB host")
        return f"{base}/wb/{parsed.hostname}" + urlunsplit(("", "", parsed.path, parsed.query, ""))
    if token_value and "glado-wb-simulator" in str(token_value):
        raise ValueError("Simulator credentials cannot be used against real WB")
    # The JWT issuer is encoded; detect it as well as the signature marker.
    if token_value:
        try:
            encoded = str(token_value).split('.')[1]
            payload = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        except (ValueError, IndexError, UnicodeError, TypeError):
            pass
        else:
            if isinstance(payload,dict) and payload.get('iss') == 'glado-wb-simulator':
                raise ValueError("Simulator credentials cannot be used against real WB")
    if token_value and os.getenv("GLADO_PRODUCTION") == "1":
        from common.wb_api import validate_glado_wb_token
        validate_glado_wb_token(token_value, require_full_access=False)
        from common.wb_api import WB_API_CACHE_TTLS, WAREHOUSE_REPORT_URL
        endpoint = "https://" + parsed.netloc + parsed.path
        reads = {path for verb, path, ttl in WB_API_CACHE_TTLS} | {WAREHOUSE_REPORT_URL}
        reports = "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/"
        # GET pause/start mutate the campaign. New paths need an explicit review.
        writes = set(WRITE_EFFECTS)
        from uuid import UUID
        if endpoint.startswith(WAREHOUSE_REPORT_URL + "/tasks/"):
            parts = endpoint[len(WAREHOUSE_REPORT_URL + "/tasks/"):].split("/")
            if len(parts) != 2 or parts[1] not in {"status", "download"} or str(UUID(parts[0])) != parts[0]:
                raise ValueError("Недопустимый адрес задания WB")
        elif endpoint.startswith(reports):
            UUID(endpoint[len(reports):])
        elif endpoint not in writes | reads | {
            "https://advert-api.wildberries.ru/api/advert/v1/bids/min",
            "https://advert-api.wildberries.ru/api/advert/v0/bids/recommendations",
            "https://discounts-prices-api.wildberries.ru/api/v2/history/tasks",
            "https://discounts-prices-api.wildberries.ru/api/v2/history/goods/task",
        }:
            raise ValueError("Операция WB не разрешена")
        if (parsed.scheme != "https" or parsed.hostname not in WB_HOSTS or
                parsed.path.endswith(("/supplier/stocks", "/stocks-report/wb-warehouses")) or
                not wb_access(write=endpoint in writes)):
            raise ValueError("Обращение к WB приостановлено")
    return url


def wb_download_url(url):
    """In sandbox mode, even user-provided media must remain in the sandbox."""
    base = simulator_url()
    if not base:
        return url
    parsed, target = urlsplit(url), urlsplit(base)
    if (parsed.scheme, parsed.netloc) == (target.scheme, target.netloc) and not parsed.username:
        return url
    public = urlsplit(os.getenv("WB_SIMULATOR_PUBLIC_URL", ""))
    if public.hostname and (parsed.scheme, parsed.netloc) == (public.scheme, public.netloc) and not parsed.username:
        return base + urlunsplit(("", "", parsed.path, parsed.query, ""))
    if parsed.hostname in WB_HOSTS:
        return wb_transport_url(url)
    raise ValueError("External media downloads are disabled in WB simulator mode")
