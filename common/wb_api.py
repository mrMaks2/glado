import logging
import base64
import hashlib
import json as json_lib
from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Q

from api_tokens.models import UserWBToken

logger = logging.getLogger("wb_api")

SELLER_INFO_URL = "https://common-api.wildberries.ru/api/v1/seller-info"
WB_API_STALE_CACHE_TTL = 60 * 60
WB_TOKEN_CATEGORY_BITS = {
    "Контент": 1,
    "Аналитика": 2,
    "Цены и скидки": 3,
    "Статистика": 5,
    "Продвижение": 6,
    "Отзывы и вопросы": 7,
}
GLADO_REQUIRED_TOKEN_CATEGORIES = tuple(WB_TOKEN_CATEGORY_BITS)
WB_DATA_SYNC_CATEGORIES = {"Аналитика", "Статистика", "Продвижение"}
WB_FEATURE_TOKEN_REQUIREMENTS = {
    "sales_funnel": {"Аналитика"},
    "daily_analytics": {"Аналитика", "Статистика"},
    "leftovers": {"Аналитика", "Статистика"},
    "unit_economics": {"Статистика", "Продвижение"},
    "search_seo": {"Аналитика"},
    "product_cards": {"Контент"},
    "auto_replies": {"Отзывы и вопросы"},
    "repricer": {"Цены и скидки"},
    "autobidder": {"Продвижение"},
    "ab_tests": {"Контент", "Продвижение"},
}
WB_WRITE_FEATURES = {"product_cards", "auto_replies", "repricer", "autobidder", "ab_tests"}

# Read-like WB endpoints that are commonly triggered from UI actions.
# TTL equals the safe interval implied by the published rate window.
WB_API_CACHE_TTLS = (
    ("GET", "https://common-api.wildberries.ru/api/v1/seller-info", 60),
    ("POST", "https://content-api.wildberries.ru/content/v2/get/cards/list", 1),
    ("GET", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter", 6),
    ("GET", "https://feedbacks-api.wildberries.ru/api/v1/feedbacks", 1),
    ("GET", "https://advert-api.wildberries.ru/adv/v1/promotion/count", 5),
    ("POST", "https://advert-api.wildberries.ru/adv/v1/promotion/adverts", 5),
    ("GET", "https://advert-api.wildberries.ru/adv/v3/fullstats", 60),
    ("GET", "https://advert-api.wildberries.ru/adv/v1/upd", 60),
    ("GET", "https://statistics-api.wildberries.ru/api/v1/supplier/orders", 60),
    ("GET", "https://statistics-api.wildberries.ru/api/v1/supplier/sales", 60),
    ("GET", "https://statistics-api.wildberries.ru/api/v1/supplier/stocks", 60),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/wb-warehouses", 20),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/analytics/v3/sales-funnel/products/history", 20),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts", 20),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads", 20),
    ("GET", "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/", 20),
)


class WBAPIError(Exception):
    def __init__(self, message, status_code=None, payload=None):
        self.status_code = status_code
        self.payload = payload
        super().__init__(message)


def _normalized_url(url):
    parsed = urlparse(str(url))
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _stable_json(value):
    return json_lib.dumps(value or {}, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def _positive_int(value, default=0):
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def wb_cache_ttl(method, url, *, cache_ttl=None, use_cache=None):
    if use_cache is False:
        return 0
    if cache_ttl is not None:
        return max(0, int(cache_ttl))

    method = str(method or "GET").upper()
    normalized = _normalized_url(url)
    for rule_method, rule_url, ttl in WB_API_CACHE_TTLS:
        if method == rule_method and normalized.startswith(rule_url):
            return int(ttl)
    return 0


def wb_cache_ttl_from_headers(headers, fallback_ttl=0):
    if not headers:
        return int(fallback_ttl or 0)
    retry_ttl = _positive_int(headers.get("X-Ratelimit-Retry") or headers.get("Retry-After"))
    reset_ttl = _positive_int(headers.get("X-Ratelimit-Reset"))
    if reset_ttl > 3600:
        reset_ttl = 0
    return max(int(fallback_ttl or 0), retry_ttl, reset_ttl if retry_ttl else 0)


def wb_cache_key(method, url, token_value, *, params=None, json_body=None, expect_json=True):
    token_hash = hashlib.sha256(str(token_value or "").encode("utf-8")).hexdigest()
    payload = {
        "method": str(method or "GET").upper(),
        "url": _normalized_url(url),
        "token": token_hash,
        "params": params or {},
        "json": json_body or {},
        "expect_json": bool(expect_json),
    }
    digest = hashlib.sha256(_stable_json(payload).encode("utf-8")).hexdigest()
    return f"wb_api:response:{digest}"


def get_wb_cached_response(method, url, token_value, *, params=None, json_body=None, expect_json=True, cache_ttl=None, use_cache=None, stale=False):
    ttl = wb_cache_ttl(method, url, cache_ttl=cache_ttl, use_cache=use_cache)
    if ttl <= 0:
        return None
    key = wb_cache_key(method, url, token_value, params=params, json_body=json_body, expect_json=expect_json)
    cached = cache.get(f"{key}:stale" if stale else key)
    if cached is None:
        return None
    logger.info("WB API cache hit for %s %s%s", method, _normalized_url(url), " stale" if stale else "")
    return cached


def set_wb_cached_response(method, url, token_value, value, *, params=None, json_body=None, expect_json=True, cache_ttl=None, use_cache=None, response_headers=None):
    base_ttl = wb_cache_ttl(method, url, cache_ttl=cache_ttl, use_cache=use_cache)
    ttl = wb_cache_ttl_from_headers(response_headers, base_ttl)
    if ttl <= 0 or value is None:
        return False
    key = wb_cache_key(method, url, token_value, params=params, json_body=json_body, expect_json=expect_json)
    cache.set(key, value, timeout=ttl)
    cache.set(f"{key}:stale", value, timeout=max(WB_API_STALE_CACHE_TTL, ttl * 10))
    logger.info("WB API cache set for %s %s, ttl=%ss", method, _normalized_url(url), ttl)
    return True


def get_accessible_wb_tokens(user):
    """Tokens owned by the account or shared through an active workspace membership."""

    if not user or not getattr(user, "is_authenticated", False):
        return UserWBToken.objects.none()
    queryset = UserWBToken.objects.get_active_tokens().filter(
        Q(user=user)
        | Q(
            cabinet__workspace__memberships__user=user,
            cabinet__workspace__memberships__is_active=True,
        )
    )
    active_workspace_id = getattr(user, "_glado_active_workspace_id", None)
    if active_workspace_id:
        from workspaces.models import Membership

        workspace_scope = Q(cabinet__workspace_id=active_workspace_id)
        owns_workspace = Membership.objects.filter(
            user=user,
            workspace_id=active_workspace_id,
            workspace__organization__owner=user,
            is_active=True,
        ).exists()
        if owns_workspace:
            # Keep pre-workspace tokens visible until their normalized cabinet is created.
            workspace_scope |= Q(user=user, cabinet__isnull=True)
        queryset = queryset.filter(workspace_scope)
    return queryset.distinct()


def get_user_wb_token(user, token_id=None):
    queryset = get_accessible_wb_tokens(user)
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
        payload = json_lib.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def inspect_wb_token_permissions(token_value):
    payload = decode_wb_token_payload(token_value)
    try:
        scope = int(payload.get("s") or 0)
    except (TypeError, ValueError):
        scope = 0

    categories = [
        name
        for name, bit in WB_TOKEN_CATEGORY_BITS.items()
        if scope & (1 << bit)
    ]
    try:
        expires_at = int(payload.get("exp") or 0)
    except (TypeError, ValueError):
        expires_at = 0

    token_type = {1: "basic", 2: "test", 3: "personal", 4: "service"}.get(payload.get("acc"), "unknown")
    return {
        "payload": payload,
        "token_type": token_type,
        "is_personal": token_type == "personal" and payload.get("for") == "self" and payload.get("t") is False,
        "read_only": bool(scope & (1 << 30)),
        "categories": categories,
        "missing_categories": [name for name in GLADO_REQUIRED_TOKEN_CATEGORIES if name not in categories],
        "expires_at": expires_at,
        "expired": bool(expires_at and expires_at <= int(datetime.now().timestamp())),
    }


def validate_glado_wb_token(token_value, *, require_full_access=True):
    info = inspect_wb_token_permissions(token_value)
    if not info["payload"]:
        raise ValidationError("WB API токен должен быть корректным JWT.")
    if not info["is_personal"]:
        raise ValidationError("Для GlaDO нужен Personal token, созданный для собственной интеграции.")
    if info["expired"]:
        raise ValidationError("Срок действия WB API токена истёк. Создайте новый Personal token.")
    if require_full_access and info["missing_categories"]:
        raise ValidationError(
            "В WB API токене отсутствуют категории: "
            + ", ".join(info["missing_categories"])
            + "."
        )
    if require_full_access and info["read_only"]:
        raise ValidationError(
            "WB API токен создан в режиме Read Only. Для карточек, A/B-тестов, "
            "автобиддера, репрайсера и автоответов требуется общий режим Read and Write."
        )
    return info


def wb_token_access_profile(token_or_info):
    """Return UI-safe per-feature access derived from WB JWT claims."""

    if isinstance(token_or_info, dict):
        categories = set(token_or_info.get("categories") or [])
        read_only = bool(token_or_info.get("read_only"))
        auth_error = str(token_or_info.get("last_auth_error") or "").strip()
    else:
        categories = set(getattr(token_or_info, "token_permissions", None) or [])
        read_only = bool(getattr(token_or_info, "token_read_only", False))
        auth_error = str(getattr(token_or_info, "last_auth_error", "") or "").strip()
        if is_demo_token(token_or_info):
            categories = set(GLADO_REQUIRED_TOKEN_CATEGORIES)
            read_only = False
        elif not categories and getattr(token_or_info, "wb_api_token", None):
            decoded = inspect_wb_token_permissions(token_or_info.wb_api_token)
            categories = set(decoded["categories"])
            read_only = decoded["read_only"]

    capabilities = []
    missing_by_feature = {}
    for feature, required_categories in WB_FEATURE_TOKEN_REQUIREMENTS.items():
        missing = sorted(required_categories - categories)
        if feature in WB_WRITE_FEATURES and read_only:
            missing.append("Read and Write")
        if auth_error:
            missing.append("действующая авторизация WB")
        if missing:
            missing_by_feature[feature] = missing
        else:
            capabilities.append(feature)

    missing_categories = [name for name in GLADO_REQUIRED_TOKEN_CATEGORIES if name not in categories]
    full_access = not missing_categories and not read_only and not auth_error
    warning_parts = []
    if missing_categories:
        warning_parts.append("не хватает категорий: " + ", ".join(missing_categories))
    if read_only:
        warning_parts.append("включён режим Read Only")
    if auth_error:
        warning_parts.append(auth_error)

    return {
        "full_access": full_access,
        "data_sync_allowed": bool(categories & WB_DATA_SYNC_CATEGORIES) and not auth_error,
        "capabilities": sorted(capabilities),
        "missing_categories": missing_categories,
        "missing_by_feature": missing_by_feature,
        "warning": (
            "У токена ограниченный доступ: " + "; ".join(warning_parts) + "."
            if warning_parts
            else ""
        ),
    }


def wb_token_supports_feature(token, feature):
    if feature not in WB_FEATURE_TOKEN_REQUIREMENTS:
        return True
    return feature in wb_token_access_profile(token)["capabilities"]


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
    cache.set(cache_key, info, timeout=60)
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


def wb_request(method, url, token_value, *, params=None, json=None, timeout=40, expected=(200,), cache_ttl=None, use_cache=None):
    cached = get_wb_cached_response(
        method,
        url,
        token_value,
        params=params,
        json_body=json,
        cache_ttl=cache_ttl,
        use_cache=use_cache,
    )
    if cached is not None:
        return cached

    authorization = str(token_value or "")
    if not authorization.lower().startswith("bearer "):
        authorization = f"Bearer {authorization}"
    headers = {"Authorization": authorization}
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
        if response.status_code == 429:
            stale = get_wb_cached_response(
                method,
                url,
                token_value,
                params=params,
                json_body=json,
                cache_ttl=cache_ttl,
                use_cache=use_cache,
                stale=True,
            )
            if stale is not None:
                logger.warning("WB API %s %s returned 429, serving stale cache", method, url)
                return stale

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
        result = response.json()
    except ValueError as exc:
        raise WBAPIError("WB API вернул не JSON ответ", status_code=response.status_code) from exc
    set_wb_cached_response(
        method,
        url,
        token_value,
        result,
        params=params,
        json_body=json,
        cache_ttl=cache_ttl,
        use_cache=use_cache,
        response_headers=response.headers,
    )
    return result


def number(value, default=0):
    try:
        if value in ("", None):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default
