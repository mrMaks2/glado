"""Explicit transport seam: real WB by default, isolated simulator when enabled."""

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


def wb_access(*, write=False):
    if simulator_url():
        return True
    return os.getenv("GLADO_WB_READ", "").lower() == "true" and (
        not write or os.getenv("GLADO_WB_WRITE", "").lower() == "true")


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
    base = simulator_url()
    parsed = urlsplit(url)
    if base:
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
        from common.wb_api import WB_API_CACHE_TTLS
        endpoint = "https://" + parsed.netloc + parsed.path
        reads = {path for verb, path, ttl in WB_API_CACHE_TTLS}
        reports = "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/"
        # GET pause/start mutate the campaign. New paths need an explicit review.
        writes = {
            "https://advert-api.wildberries.ru/adv/v0/start",
            "https://advert-api.wildberries.ru/adv/v0/pause",
            "https://advert-api.wildberries.ru/api/advert/v1/bids",
            "https://content-api.wildberries.ru/content/v2/cards/update",
            "https://content-api.wildberries.ru/content/v3/media/save",
            "https://content-api.wildberries.ru/content/v3/media/file",
            "https://discounts-prices-api.wildberries.ru/api/v2/upload/task",
            "https://feedbacks-api.wildberries.ru/api/v1/feedbacks/answer",
        }
        from uuid import UUID
        if endpoint.startswith(reports):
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
