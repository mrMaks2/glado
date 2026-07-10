import logging
import base64
import hashlib
import json
from datetime import datetime, timedelta

import requests
from django.core.cache import cache
from django.core.exceptions import ValidationError

from api_tokens.models import UserWBToken

logger = logging.getLogger("wb_api")

SELLER_INFO_URL = "https://common-api.wildberries.ru/api/v1/seller-info"


class WBAPIError(Exception):
    def __init__(self, message, status_code=None, payload=None):
        self.status_code = status_code
        self.payload = payload
        super().__init__(message)


def get_user_wb_token(user, token_id=None):
    queryset = UserWBToken.objects.get_active_tokens(user=user)
    if token_id:
        try:
            return queryset.get(id=token_id)
        except UserWBToken.DoesNotExist as exc:
            raise ValidationError("Кабинет WB не найден или токен отключен") from exc

    token = queryset.order_by("token_name").first()
    if not token:
        raise ValidationError("Добавьте WB API токен")
    return token


def is_demo_token(token):
    value = getattr(token, "wb_api_token", "") or ""
    return value.startswith("demo-wb-token")


def decode_wb_token_payload(token_value):
    try:
        payload_part = str(token_value).split(".")[1]
    except IndexError:
        return {}

    payload_part += "=" * (-len(payload_part) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload_part.encode("utf-8"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def get_wb_token_seller_id(token_value):
    payload = decode_wb_token_payload(token_value)
    for key in ("seller_id", "sellerId", "supplier_id", "supplierId", "supplierID", "sid"):
        value = payload.get(key)
        if value not in ("", None):
            return str(value)
    return ""


def get_wb_seller_info(token_value):
    cache_key = "wb:seller-info:" + hashlib.sha256(str(token_value).encode("utf-8")).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        return cached

    info = wb_request("GET", SELLER_INFO_URL, token_value, timeout=20)
    if not isinstance(info, dict):
        info = {}
    cache.set(cache_key, info, timeout=60 * 60)
    return info


def resolve_wb_seller_id_from_token_value(token_value):
    seller_id = get_wb_token_seller_id(token_value)
    if seller_id:
        return seller_id

    info = get_wb_seller_info(token_value)
    for key in ("seller_id", "sellerId", "supplier_id", "supplierId", "supplierID", "sid"):
        value = info.get(key)
        if value not in ("", None):
            return str(value)
    return ""


def resolve_wb_seller_id(token):
    saved_seller_id = getattr(token, "seller_id", "") or ""
    if saved_seller_id:
        return str(saved_seller_id)

    token_value = getattr(token, "wb_api_token", "") or ""
    return resolve_wb_seller_id_from_token_value(token_value)


def parse_date_pair(data, default_days=14):
    today = datetime.now().date()
    default_start = today - timedelta(days=default_days)
    default_end = today - timedelta(days=1)

    def parse(value, fallback):
        if not value:
            return fallback
        if hasattr(value, "date"):
            return value.date()
        try:
            return datetime.strptime(str(value), "%Y-%m-%d").date()
        except ValueError:
            return fallback

    date_from = parse(data.get("date_from") or data.get("dateFrom"), default_start)
    date_to = parse(data.get("date_to") or data.get("dateTo"), default_end)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


def wb_request(method, url, token_value, *, params=None, json=None, timeout=40, expected=(200,)):
    headers = {"Authorization": token_value}
    try:
        response = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise WBAPIError(f"WB API недоступен: {exc}") from exc

    if response.status_code not in expected:
        payload = None
        try:
            payload = response.json()
        except ValueError:
            payload = response.text
        logger.warning("WB API %s %s failed: %s %s", method, url, response.status_code, payload)
        raise WBAPIError(
            f"WB API вернул ошибку {response.status_code}",
            status_code=response.status_code,
            payload=payload,
        )

    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise WBAPIError("WB API вернул не JSON ответ", status_code=response.status_code) from exc


def number(value, default=0):
    try:
        if value in ("", None):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default
