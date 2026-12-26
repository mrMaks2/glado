import logging
import base64
import hashlib
import json as json_lib
import math
import random
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Q

from api_tokens.models import UserWBToken
from api_tokens.security import ensure_operational_token_value

logger = logging.getLogger("wb_api")

SELLER_INFO_URL = "https://common-api.wildberries.ru/api/v1/seller-info"
WB_API_STALE_CACHE_TTL = 60 * 60
WB_BASIC_RATE_LIMIT_FACTOR = max(
    1.0,
    float(getattr(settings, "WB_BASIC_RATE_LIMIT_FACTOR", 2.0)),
)
WB_RATE_LIMIT_LOCK_TTL = 5
WB_RATE_LIMIT_MAX_SLEEP = max(
    10,
    int(getattr(settings, "WB_API_RATE_LIMIT_MAX_SLEEP", 180)),
)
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
    "leftovers": {"Аналитика"},  # Order-based reports additionally check Статистика in StocksOrdersForm.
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
WB_FUNNEL_PRODUCTS_URL = "https://seller-analytics-api.wildberries.ru/api/analytics/v3/sales-funnel/products"
WB_API_CACHE_TTLS = (
    ("GET", "https://common-api.wildberries.ru/api/v1/seller-info", 60),
    ("POST", "https://content-api.wildberries.ru/content/v2/get/cards/list", 1),
    ("GET", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter", 6),
    ("POST", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter", 6),
    ("GET", "https://feedbacks-api.wildberries.ru/api/v1/feedbacks", 1),
    ("GET", "https://advert-api.wildberries.ru/adv/v1/promotion/count", 5),
    ("GET", "https://advert-api.wildberries.ru/api/advert/v2/adverts", 1),
    ("GET", "https://advert-api.wildberries.ru/api/advert/v3/adverts", 1),
    ("GET", "https://advert-api.wildberries.ru/adv/v3/fullstats", 60),
    ("GET", "https://advert-api.wildberries.ru/adv/v1/upd", 60),
    ("GET", "https://statistics-api.wildberries.ru/api/v1/supplier/orders", 60),
    ("GET", "https://statistics-api.wildberries.ru/api/v1/supplier/sales", 60),
    ("POST", WB_FUNNEL_PRODUCTS_URL, 0),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts", 20),
    ("POST", "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads", 20),
    ("GET", "https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/", 20),
)

# WB publishes limits per seller account and endpoint/category. The values
# below are the regular-token intervals from the method documentation.
# Basic/Test tokens use endpoint-specific reduced quotas below. Response
# X-RateLimit headers can extend the wait dynamically.
WB_API_RATE_LIMIT_RULES = (
    ("https://common-api.wildberries.ru/api/v1/seller-info", "common:seller-info", 60.0),
    ("https://content-api.wildberries.ru/", "content", 0.6),
    ("https://discounts-prices-api.wildberries.ru/", "prices", 0.6),
    ("https://statistics-api.wildberries.ru/api/v1/supplier/orders", "statistics:orders", 60.0),
    ("https://statistics-api.wildberries.ru/api/v1/supplier/sales", "statistics:sales", 60.0),
    ("https://advert-api.wildberries.ru/adv/v3/fullstats", "promotion:fullstats", 20.0),
    ("https://advert-api.wildberries.ru/adv/v1/upd", "promotion:expenses", 60.0),
    ("https://advert-api.wildberries.ru/adv/v1/promotion/count", "promotion:campaign-count", 5.0),
    ("https://advert-api.wildberries.ru/api/advert/v2/adverts", "promotion:campaigns", 1.0),
    ("https://advert-api.wildberries.ru/api/advert/v3/adverts", "promotion:campaigns", 1.0),
    ("https://advert-api.wildberries.ru/", "promotion:write", 0.5),
    (
        "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts",
        "analytics:search-texts",
        20.0,
    ),
    ("https://seller-analytics-api.wildberries.ru/", "analytics", 20.0),
    ("https://feedbacks-api.wildberries.ru/", "feedbacks", 1.0),
    ("https://buyer-chat-api.wildberries.ru/", "buyer-chat", 1.0),
    ("https://marketplace-api.wildberries.ru/", "marketplace", 0.2),
    ("https://supplies-api.wildberries.ru/", "supplies", 1.0),
    ("https://returns-api.wildberries.ru/", "returns", 1.0),
    ("https://documents-api.wildberries.ru/", "documents", 1.0),
    ("https://finance-api.wildberries.ru/", "finance", 1.0),
    ("https://common-api.wildberries.ru/", "common", 1.0),
)

# Basic/Test token quotas are not a uniform multiplier of the regular quota.
# Keep the rules endpoint-specific so a strict analytics method cannot consume
# the allowance of a fast content or promotion method. Values not listed here
# retain the conservative configurable multiplier for backwards compatibility.
#
# The search-text report is intentionally limited to one call per hour for a
# Basic token. Other entries preserve the currently published reduced tier for
# the methods used by GlaDO and can be overridden through Django settings when
# WB changes a contract without requiring an application release.
WAREHOUSE_REPORT_URL = "https://seller-analytics-api.wildberries.ru/api/v1/warehouse_remains"
WB_BASIC_RATE_LIMIT_RULES = (
    (WAREHOUSE_REPORT_URL, 900.0),
    ("https://statistics-api.wildberries.ru/api/v1/supplier/orders", 10800.0),
    ("https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads", 3600.0),
    (
        "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts",
        3600.0,
    ),
    ("https://seller-analytics-api.wildberries.ru/", 1800.0),
    ("https://advert-api.wildberries.ru/adv/v3/fullstats", 3600.0),
    ("https://advert-api.wildberries.ru/api/advert/v0/bids/recommendations", 3600.0),
    ("https://advert-api.wildberries.ru/api/advert/v1/bids/min", 3600.0),
    ("https://advert-api.wildberries.ru/adv/v1/promotion/count", 900.0),
    ("https://advert-api.wildberries.ru/api/advert/v2/adverts", 3600.0),
    ("https://advert-api.wildberries.ru/api/advert/v3/adverts", 3600.0),
    ("https://advert-api.wildberries.ru/", 3600.0),
    ("https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter", 900.0),
    ("https://discounts-prices-api.wildberries.ru/", 900.0),
    ("https://content-api.wildberries.ru/", 1800.0),
    ("https://statistics-api.wildberries.ru/", 7200.0),
    ("https://feedbacks-api.wildberries.ru/", 720.0),
)

class WBAPIError(Exception):
    def __init__(self, message, status_code=None, payload=None):
        self.status_code = status_code
        self.payload = payload
        super().__init__(message)


def _normalized_url(url):
    parsed = urlparse(str(url))
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def normalize_wb_token_value(token_value):
    value = str(token_value or "").strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


def wb_authorization_headers(token_value, extra_headers=None):
    """Independent Basic integration: never send service credentials."""

    info = inspect_wb_token_permissions(token_value)
    if info["token_type"] in {"service", "personal", "test"}:
        raise ValidationError("GlaDO поддерживает только Базовый токен WB API.")

    headers = {
        str(key): value
        for key, value in dict(extra_headers or {}).items()
        if str(key).lower() != "x-client-secret"
    }
    headers["Authorization"] = f"Bearer {normalize_wb_token_value(token_value)}"
    return headers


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
    token_hash = hashlib.sha256(normalize_wb_token_value(token_value).encode("utf-8")).hexdigest()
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


def get_accessible_wb_tokens(user, *, include_deleted=False):
    """Tokens owned by the account or shared through an active workspace membership."""

    if not user or not getattr(user, "is_authenticated", False):
        return UserWBToken.objects.none()
    token_manager = UserWBToken.objects if include_deleted else UserWBToken.objects.get_active_tokens()
    queryset = token_manager.filter(
        Q(user=user)
        | Q(
            cabinet__workspace__memberships__user=user,
            cabinet__workspace__memberships__is_active=True,
        )
    )
    from workspaces.services import get_primary_workspace_membership
    membership = get_primary_workspace_membership(user)
    active_workspace_id = membership.workspace_id if membership else None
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
    if include_deleted:
        return queryset.filter(
            Q(cabinet__isnull=True) | Q(cabinet__workspace__is_active=True)
        ).distinct()
    return queryset.filter(Q(cabinet__isnull=True) | Q(cabinet__is_active=True,
                           cabinet__workspace__is_active=True)).distinct()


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
    token_value = normalize_wb_token_value(token_value)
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
        "is_basic": token_type == "basic" and payload.get("t") is False,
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
    if not info["is_basic"]:
        raise ValidationError(
            "Для независимого подключения GlaDO нужен Базовый токен WB API. "
            "Сервисные, персональные и тестовые токены не принимаются."
        )
    if info["expired"]:
        raise ValidationError("Срок действия WB API токена истёк. Создайте новый Basic Token.")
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
        token_type = token_or_info.get("token_type", "unknown")
    else:
        categories = set(getattr(token_or_info, "token_permissions", None) or [])
        read_only = bool(getattr(token_or_info, "token_read_only", False))
        auth_error = str(getattr(token_or_info, "last_auth_error", "") or "").strip()
        token_type = getattr(token_or_info, "token_type", "unknown")
        if is_demo_token(token_or_info):
            categories = set(GLADO_REQUIRED_TOKEN_CATEGORIES)
            read_only = False
        elif not categories and getattr(token_or_info, "wb_api_token", None):
            decoded = inspect_wb_token_permissions(token_or_info.wb_api_token)
            categories = set(decoded["categories"])
            read_only = decoded["read_only"]
            token_type = decoded["token_type"]

    isolated_test_token = False
    if token_type == "test" and not isinstance(token_or_info, dict):
        from common.wb_transport import simulator_url
        if simulator_url():
            from wb_simulator.tokens import decode_simulator_token
            try:
                decode_simulator_token(token_or_info.wb_api_token, check_expiry=False)
            except ValueError:
                pass
            else:
                isolated_test_token = True
        elif getattr(settings, "WB_OFFICIAL_SANDBOX", False):
            from wb_sandbox.client import SandboxError, test_claims
            try:
                test_claims(token_or_info.wb_api_token)
            except SandboxError as exc:
                auth_error = str(exc)
            else:
                isolated_test_token = True
    if token_type in {"personal", "service", "test"} and not isolated_test_token:
        auth_error = "Подключение не поддерживается: нужен Базовый токен WB API"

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
    cache_key = "wb:seller-info:" + hashlib.sha256(normalize_wb_token_value(token_value).encode("utf-8")).hexdigest()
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


def _rate_limit_rule(url):
    normalized = _normalized_url(url)
    if normalized == WAREHOUSE_REPORT_URL:
        return "warehouse-remains:create", 60.0
    if normalized.startswith(WAREHOUSE_REPORT_URL + "/tasks/"):
        # A new report UUID must not create another quota for the same seller.
        action = normalized.rsplit("/", 1)[-1]
        return "warehouse-remains:" + action, 5.0 if action == "status" else 60.0
    for prefix, group, interval in WB_API_RATE_LIMIT_RULES:
        if normalized.startswith(prefix):
            return group, float(interval)
    parsed = urlparse(normalized)
    return f"host:{parsed.netloc or 'unknown'}", 1.0


def basic_rate_limit_interval(url, regular_interval):
    """Return the endpoint-specific safe interval for a Basic/Test token."""

    normalized = _normalized_url(url)
    floor = next((seconds for prefix, seconds in WB_BASIC_RATE_LIMIT_RULES if normalized.startswith(prefix)), 0.05)
    configured = getattr(settings, "WB_BASIC_RATE_LIMIT_INTERVALS", {}) or {}
    if isinstance(configured, dict):
        for prefix, interval in sorted(configured.items(), key=lambda item: len(str(item[0])), reverse=True):
            if normalized.startswith(str(prefix)):
                try:
                    return max(floor, float(interval))
                except (TypeError, ValueError):
                    logger.warning("Invalid WB basic rate interval for %s: %r", prefix, interval)

    for prefix, interval in WB_BASIC_RATE_LIMIT_RULES:
        if normalized.startswith(prefix):
            return max(0.05, float(interval))
    return max(0.05, float(regular_interval) * WB_BASIC_RATE_LIMIT_FACTOR)


def wb_rate_limit_context(url, token_value):
    raw_token = normalize_wb_token_value(token_value)
    info = inspect_wb_token_permissions(raw_token)
    token_type = info["token_type"]
    seller_id = get_wb_token_seller_id(raw_token)
    # When the seller claim is missing, never grant independent quotas
    # simply because two credentials have different signatures.
    account_scope = seller_id or "unknown-seller"
    group, interval = _rate_limit_rule(url)
    # No credential or token claim can enable an elevated partnership tier.
    interval = basic_rate_limit_interval(url, interval)
    scope_digest = hashlib.sha256(
        f"{account_scope}:{group}".encode("utf-8")
    ).hexdigest()
    return {
        "key": f"wb_api:rate:{scope_digest}",
        "group": group,
        "token_type": token_type,
        "interval": max(0.05, float(interval)),
    }


def _shared_float(key):
    value = cache.get(key)
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def reserve_wb_api_slot(url, token_value, *, lock_timeout=2.0):
    """Reserve one distributed request slot and return seconds to wait."""

    from common.wb_transport import simulator_url, wb_transport_url
    if simulator_url():
        wb_transport_url(url, token_value)
        return 0

    context = wb_rate_limit_context(url, token_value)
    lock_key = f"{context['key']}:lock"
    next_key = f"{context['key']}:next"
    blocked_key = f"{context['key']}:blocked"
    owner = f"{threading.get_ident()}:{time.monotonic_ns()}"
    deadline = time.monotonic() + max(0.1, float(lock_timeout))

    while time.monotonic() < deadline:
        if cache.add(lock_key, owner, timeout=WB_RATE_LIMIT_LOCK_TTL):
            try:
                now = time.time()
                wait = max(
                    0.0,
                    _shared_float(next_key) - now,
                    _shared_float(blocked_key) - now,
                )
                if wait <= 0:
                    cache.set(
                        next_key,
                        now + context["interval"],
                        timeout=max(5, math.ceil(context["interval"] * 4)),
                    )
                return wait
            finally:
                if cache.get(lock_key) == owner:
                    cache.delete(lock_key)
        time.sleep(0.025)

    # A busy lock does not give a different worker a new seller allowance.
    logger.warning("WB API shared rate limiter busy for %s", context["group"])
    return max(1.0, context["interval"])


def acquire_wb_api_slot(url, token_value, *, max_wait=WB_RATE_LIMIT_MAX_SLEEP):
    deadline = time.monotonic() + max(0.1, float(max_wait))
    while True:
        wait = reserve_wb_api_slot(url, token_value)
        if wait <= 0:
            return
        remaining = deadline - time.monotonic()
        if wait > remaining:
            raise WBAPIError(
                "Безопасный лимит запросов WB API временно исчерпан. Повторите операцию позже.",
                status_code=429,
                payload={"retry_after": max(1, math.ceil(wait))},
            )
        time.sleep(min(wait + random.uniform(0.01, 0.08), remaining))


async def acquire_wb_api_slot_async(url, token_value, *, max_wait=WB_RATE_LIMIT_MAX_SLEEP):
    import asyncio

    deadline = time.monotonic() + max(0.1, float(max_wait))
    while True:
        wait = reserve_wb_api_slot(url, token_value)
        if wait <= 0:
            return
        remaining = deadline - time.monotonic()
        if wait > remaining:
            raise WBAPIError(
                "Безопасный лимит запросов WB API временно исчерпан. Повторите операцию позже.",
                status_code=429,
                payload={"retry_after": max(1, math.ceil(wait))},
            )
        await asyncio.sleep(min(wait + random.uniform(0.01, 0.08), remaining))


def wb_retry_after(response_headers, default=1):
    headers = response_headers or {}
    retry_after = _positive_int(
        headers.get("X-Ratelimit-Retry")
        or headers.get("Retry-After")
        or headers.get("x-ratelimit-retry")
        or headers.get("retry-after")
    )
    reset_after = _positive_int(
        headers.get("X-Ratelimit-Reset") or headers.get("x-ratelimit-reset")
    )
    if reset_after > 3600:
        reset_after = 0
    return max(1, retry_after or reset_after or int(default or 1))


def observe_wb_api_response(url, token_value, response_headers, status_code):
    """Apply WB's adaptive rate-limit headers to all workers."""

    from monitoring.broker import observe_wb_response
    observe_wb_response(url, status_code)

    context = wb_rate_limit_context(url, token_value)
    headers = response_headers or {}
    remaining_raw = headers.get("X-Ratelimit-Remaining") or headers.get("x-ratelimit-remaining")
    try:
        remaining = int(float(remaining_raw)) if remaining_raw not in (None, "") else None
    except (TypeError, ValueError):
        remaining = None

    if int(status_code or 0) == 429:
        wait = wb_retry_after(headers, default=math.ceil(context["interval"]))
    elif remaining is not None and remaining <= 0:
        wait = wb_retry_after(headers, default=math.ceil(context["interval"]))
    else:
        return 0

    blocked_until = time.time() + wait + random.uniform(0.05, 0.2)
    cache.set(
        f"{context['key']}:blocked",
        blocked_until,
        timeout=max(5, math.ceil(wait) + 5),
    )


def wb_request(
    method,
    url,
    token_value,
    *,
    params=None,
    json=None,
    timeout=40,
    expected=(200,),
    cache_ttl=None,
    use_cache=None,
    max_retries=2,
    slot_wait=None,
):
    token_value = ensure_operational_token_value(token_value)
    from common.wb_transport import wb_transport_url, write_effect
    if getattr(settings, "WB_OFFICIAL_SANDBOX", False):
        from wb_sandbox.client import SandboxError, sandbox_read
        try:
            return sandbox_read(method, url, token_value, params=params, body=json)
        except SandboxError as exc:
            raise WBAPIError(str(exc), status_code=exc.status) from None
    from common.wb_campaigns import campaign_request_params, campaign_response
    params = campaign_request_params(url, params)
    transport_url = wb_transport_url(url, token_value)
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

    method = str(method or "GET").upper()
    headers = wb_authorization_headers(token_value)
    # Pause/resume also mutate the store even though the WB verb is GET.
    effect = write_effect(url)
    attempts = 1 if effect else max(1, int(max_retries or 1))
    response = None
    for attempt in range(attempts):
        acquire_wb_api_slot(url, token_value, max_wait=max(timeout, WB_RATE_LIMIT_MAX_SLEEP) if slot_wait is None else slot_wait)
        # Another worker may have filled the shared cache while this request
        # was waiting for its distributed rate-limit slot.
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
        try:
            if effect:
                transport_url = wb_transport_url(url, token_value)
            response = requests.request(
                method,
                transport_url,
                headers=headers,
                params=params,
                json=json,
                timeout=timeout,
                **({"allow_redirects": False} if effect or transport_url != url or url.startswith(WAREHOUSE_REPORT_URL) else {}),
            )
        except requests.RequestException as exc:
            if method in {"GET", "HEAD"} and attempt < attempts - 1:
                time.sleep(min(2 ** attempt, 5) + random.uniform(0.05, 0.2))
                continue
            raise WBAPIError(f"WB API недоступен: {exc}") from exc

        observe_wb_api_response(url, token_value, response.headers, response.status_code)
        if response.status_code == 429 and attempt < attempts - 1:
            continue
        if response.status_code >= 500 and method in {"GET", "HEAD"} and attempt < attempts - 1:
            time.sleep(min(2 ** attempt, 5) + random.uniform(0.05, 0.2))
            continue
        break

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
        result = campaign_response(url, result)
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
