import logging
import os
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from common.wb_transport import seller_page_url
from common.wb_api import WBAPIError, get_accessible_wb_tokens, is_demo_token, number, resolve_wb_seller_id, wb_request
from common.wb_dom_access import (
    WBDOMParserError,
    parse_wb_dom_prices,
    parse_wb_dom_prices_batch,
)
from accounts.entitlements import plan_limit
from catalog.services import normalized_article_ids
from statistics_app.models import Statics
from unit_economics.calculations import unit_profit
from unit_economics.services import CostResolver
from unit_economics.strategies import CommercialGuard
from unit_economics.execution_locks import locked_write

from . import market
from .models import RepricerArticleRule, RepricerLog, RepricerRule, RepricerUpload


logger = logging.getLogger("price_tools")

GOODS_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"
UPLOAD_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/upload/task"
UPLOAD_HISTORY_URL = "https://discounts-prices-api.wildberries.ru/api/v2/history/tasks"
UPLOAD_GOODS_URL = "https://discounts-prices-api.wildberries.ru/api/v2/history/goods/task"
PRICE_CACHE_TIMEOUT = int(os.getenv("WB_REPRICER_CACHE_TTL", "3600"))
REPRICER_LOCK_KEY = "price_tools:hourly_repricer:lock"
_DOM_ROWS_UNSET = object()
TRANSIENT_DOM_RETRY_STATES = {
    "wb_dom_not_ready",
    "wb_page_stuck_loading",
}


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return int(default)


def _dom_error_state(error):
    return str(getattr(error, "state", "") or error or "").strip().lower()


def _should_retry_dom_error(error):
    state = _dom_error_state(error)
    return state in TRANSIENT_DOM_RETRY_STATES or any(
        marker in state for marker in TRANSIENT_DOM_RETRY_STATES
    )


def repricer_cache_key(token_id):
    return f"price_tools:repricer:{token_id}:prices"


def get_cached_repricer_rows(token):
    cached = cache.get(repricer_cache_key(token.id))
    if isinstance(cached, dict) and cached.get("rows"):
        return cached
    return None


def cache_repricer_rows(token, rows, *, source="wb_dom"):
    payload = {
        "rows": rows,
        "source": source,
        "updated_at": timezone.now().isoformat(),
    }
    cache.set(repricer_cache_key(token.id), payload, timeout=PRICE_CACHE_TIMEOUT)
    return payload


def local_price_rows(user):
    rows = (
        Statics.objects.filter(user=user)
        .values("article_number_WB", "product_name")
        .annotate(revenue=Sum("total_sum_orders"), orders=Sum("total_num_orders"))
        .order_by("article_number_WB")
    )
    result = []
    for row in rows:
        orders = row.get("orders") or 0
        price = (row.get("revenue") or 0) / orders if orders else 0
        result.append(
            {
                "article": row["article_number_WB"],
                "product_name": row["product_name"],
                "price": round(price, 2),
                "discount": 0,
                "discounted_price": round(price, 2),
                "status": "Расчет по локальной статистике",
            }
        )
    return result


def split_articles(value):
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    elif value:
        raw_items = str(value).replace(";", ",").split(",")
    else:
        raw_items = []

    articles = []
    seen = set()
    for item in raw_items:
        article = str(item or "").strip()
        if article and article not in seen:
            seen.add(article)
            articles.append(article)
    return articles


def known_articles(user, token, payload=None, *, max_articles=None):
    # The token database list is authoritative for repricer configuration and parsing.
    articles = normalized_article_ids(token)

    if max_articles:
        return articles[: int(max_articles)]
    return articles


def product_names(user, token):
    source = Statics.objects.filter(token=token).exclude(product_name="")
    latest = source.filter(article_number_WB=OuterRef("article_number_WB")).order_by("-date", "-pk")
    return dict(source.order_by().values("article_number_WB").distinct().annotate(
        latest_title=Subquery(latest.values("product_name")[:1])
    ).values_list("article_number_WB", "latest_title"))


def resolve_cabinet_dom_seller_id(token):
    saved_seller_id = str(getattr(token, "seller_id", "") or "").strip()
    if not saved_seller_id:
        try:
            saved_seller_id = str(resolve_wb_seller_id(token) or "").strip()
        except WBAPIError as exc:
            logger.warning("Could not resolve WB seller from token %s: %s", token.id, exc)
    if saved_seller_id.isdigit():
        return saved_seller_id

    # Never infer the seller from an undocumented public endpoint.
    return ""


def serialize_dom_price_rows(user, token, parsed_rows):
    names = product_names(user, token)
    rows = []
    for article, row in parsed_rows.items():
        article = str(article)
        rows.append(
            {
                "article": article,
                "product_name": row.get("product_name") or names.get(article, ""),
                "price": number(row.get("price")),
                "discount": number(row.get("discount")),
                "discounted_price": number(row.get("discounted_price")),
                "status": row.get("status") or "WB DOM",
                "price_text": row.get("price_text", ""),
            }
        )
    return rows


def fetch_dom_price_rows(user, token):
    from accounts.usage import public_data_authorized
    if not public_data_authorized():
        raise WBDOMParserError("Цена на витрине WB недоступна")
    seller_id = resolve_cabinet_dom_seller_id(token)
    if not seller_id:
        raise WBDOMParserError("cabinet_seller_not_found")

    parsed_rows = parse_wb_dom_prices(seller_id=seller_id, billing_token=token)
    return serialize_dom_price_rows(user, token, parsed_rows)


def fetch_dom_price_rows_with_retry(user, token, *, max_attempts=None):
    """Retry transient DOM states in a fresh parser session before API fallback."""

    attempts = max_attempts or _int_env("WB_REPRICER_DOM_ATTEMPTS", 2)
    attempts = max(1, min(int(attempts), 3))
    for attempt_number in range(1, attempts + 1):
        try:
            return fetch_dom_price_rows(user, token)
        except WBDOMParserError as exc:
            if attempt_number >= attempts or not _should_retry_dom_error(exc):
                raise
            logger.info(
                "Retrying transient WB DOM state for token %s (%s/%s): %s",
                token.id,
                attempt_number + 1,
                attempts,
                exc,
            )
    return []


def retry_transient_dom_batch(batch, *, billing_tokens=None):
    """Repeat transient seller pages once after the main sequential batch."""

    results = list(batch.get("results") or [])
    retry_seller_ids = [
        str(item.get("seller_id") or "")
        for item in results
        if item.get("status") == "deferred"
        and _should_retry_dom_error(item.get("state") or item.get("error"))
    ]
    retry_seller_ids = [seller_id for seller_id in retry_seller_ids if seller_id]
    if not retry_seller_ids:
        return batch

    try:
        retry_batch = parse_wb_dom_prices_batch(retry_seller_ids, **({"billing_tokens": billing_tokens} if billing_tokens else {}))
    except Exception as exc:
        logger.warning("Transient WB DOM batch retry failed: %s", exc)
        return {
            **batch,
            "retry": {
                "processed": 0,
                "seller_ids": retry_seller_ids,
                "error": str(exc),
            },
        }
    retry_by_seller = {
        str(item.get("seller_id") or ""): item
        for item in retry_batch.get("results") or []
    }
    merged_results = []
    for original in results:
        seller_id = str(original.get("seller_id") or "")
        retried = retry_by_seller.get(seller_id)
        if not retried:
            merged_results.append(original)
            continue
        merged_results.append(
            {
                **retried,
                "attempts": 2,
                "first_attempt_state": original.get("state") or original.get("error") or "",
            }
        )

    retried_ids = set(retry_by_seller)
    deferred_ids = {
        str(item.get("seller_id") or "")
        for item in merged_results
        if item.get("status") == "deferred"
    }
    deferred_ids.update(
        str(value)
        for value in batch.get("deferred_seller_ids") or []
        if str(value) not in retried_ids
    )
    return {
        **batch,
        "processed": len(merged_results),
        "sessions": int(batch.get("sessions") or 0) + int(retry_batch.get("sessions") or 0),
        "deferred_seller_ids": sorted(value for value in deferred_ids if value),
        "results": merged_results,
        "retry": {
            "processed": retry_batch.get("processed", 0),
            "seller_ids": retry_seller_ids,
        },
    }


def fetch_wb_prices_api_rows(token, article_ids=None, *, max_articles=None, fresh=False):
    requested = set(split_articles(article_ids))
    rows = []
    seen = set()
    page_limit = 1000

    if requested:
        numeric_articles = sorted(
            int(article)
            for article in requested
            if str(article).isdigit() and int(article) > 0
        )
        requests_to_make = [
            ("POST", None, {"nmList": numeric_articles[offset : offset + page_limit]})
            for offset in range(0, len(numeric_articles), page_limit)
        ]
    else:
        requests_to_make = [
            ("GET", {"limit": page_limit, "offset": page * page_limit}, None)
            for page in range(1000)
        ]

    for method, params, json_body in requests_to_make:
        response = wb_request(
            method,
            GOODS_PRICES_URL,
            token.wb_api_token,
            params=params,
            json=json_body,
            **({"use_cache": False} if fresh else {}),
        )
        data_block = response.get("data", {}) if isinstance(response, dict) else {}
        goods = data_block.get("listGoods") or data_block.get("goods") or []
        if not isinstance(goods, list):
            raise WBAPIError("WB Prices API вернул некорректный список товаров.")

        for good in goods:
            article = str(good.get("nmID") or good.get("nmId") or "").strip()
            if not article or article in seen or (requested and article not in requested):
                continue
            sizes = good.get("sizes") or [{}]
            first_size = sizes[0] if sizes else {}
            price = number(first_size.get("price") or good.get("price"))
            discounted_price = number(first_size.get("discountedPrice") or good.get("discountedPrice"))
            discount = number(good.get("discount"))
            size_prices = {
                (decimal_number(size.get("price")), decimal_number(size.get("discountedPrice")))
                for size in sizes if isinstance(size, dict)
            }
            heterogeneous_sizes = len(size_prices) > 1
            seen.add(article)
            rows.append(
                {
                    "article": article,
                    "product_name": good.get("vendorCode") or "",
                    "price": price,
                    "discount": discount,
                    "discounted_price": discounted_price,
                    "status": "WB Prices API",
                    "seller_base_price": price,
                    "seller_discount": discount,
                    "seller_discounted_price": discounted_price,
                    "seller_price_verified": bool(price or discounted_price) and not heterogeneous_sizes,
                    "size_prices_differ": heterogeneous_sizes,
                    "price_scope": "first_size_observation" if heterogeneous_sizes else "uniform_sizes",
                }
            )
            if max_articles and len(rows) >= int(max_articles):
                break

        if max_articles and len(rows) >= int(max_articles):
            break
        if requested and requested.issubset(seen):
            break
        if not requested and len(goods) < page_limit:
            break
    else:
        if requested:
            return rows[: int(max_articles)] if max_articles else rows
        raise WBAPIError("Превышен безопасный лимит страниц WB Prices API.")

    if max_articles:
        return rows[: int(max_articles)]
    return rows


def fetch_price_rows(
    user,
    token,
    payload=None,
    *,
    max_articles=None,
    dom_rows_override=_DOM_ROWS_UNSET,
    dom_error_override=None,
    fresh=False,
):
    article_ids = known_articles(user, token, payload, max_articles=max_articles)
    if payload is not None and "article_ids" in payload:
        selected = set(split_articles(payload["article_ids"]))
        article_ids = [a for a in article_ids if str(a) in selected]
        if not article_ids:
            return [], "wb_prices_api", "Нет выбранных товаров в кабинете"
    names = product_names(user, token)
    dom_rows = [] if dom_rows_override is _DOM_ROWS_UNSET else list(dom_rows_override or [])
    dom_error = dom_error_override

    if dom_rows_override is _DOM_ROWS_UNSET:
        try:
            dom_rows = fetch_dom_price_rows_with_retry(user, token)
        except WBDOMParserError as exc:
            dom_error = exc
            logger.warning("WB DOM failed for token %s, using Prices API fallback: %s", token.id, exc)

    dom_map = {str(row.get("article")): row for row in dom_rows}
    missing_articles = [article for article in article_ids if str(article) not in dom_map]
    api_rows = []
    # The DOM parser remains the primary storefront reader. The official price
    # response is additionally merged for seller-side verification before any
    # write, because the buyer-visible DOM price can include WB discounts.
    if article_ids or not dom_rows:
        try:
            api_rows = fetch_wb_prices_api_rows(
                token,
                article_ids or missing_articles,
                max_articles=max_articles,
                **({"fresh": True} if fresh else {}),
            )
        except WBAPIError:
            if not dom_rows:
                raise
            logger.warning("WB Prices API fallback failed for token %s; returning DOM rows", token.id)

    row_map = {str(row.get("article")): dict(row) for row in dom_rows}
    for api_row in api_rows:
        article = str(api_row.get("article"))
        if article in row_map:
            row_map[article].update(
                {
                    "seller_base_price": api_row.get("seller_base_price") or api_row.get("price"),
                    "seller_discount": api_row.get("seller_discount") if api_row.get("seller_discount") is not None else api_row.get("discount"),
                    "seller_discounted_price": api_row.get("seller_discounted_price") or api_row.get("discounted_price"),
                    "seller_price_verified": api_row.get("seller_price_verified", True),
                    "seller_price_source": "WB Prices API",
                    "size_prices_differ": api_row.get("size_prices_differ", False),
                }
            )
        else:
            row_map[article] = dict(api_row)
    for article, row in row_map.items():
        if names.get(article):
            row["product_name"] = names[article]

    if article_ids:
        rows = [row_map[str(article)] for article in article_ids if str(article) in row_map]
    else:
        rows = list(row_map.values())
    if max_articles:
        rows = rows[: int(max_articles)]

    if dom_rows and api_rows:
        source = "wb_dom+prices_api_verification"
    elif dom_rows:
        source = "wb_dom"
    else:
        source = "wb_prices_api_fallback"

    return rows, source, str(dom_error or "")


def build_price_alerts(rows):
    alerts = []
    for row in rows:
        if number(row.get("discount")) >= 60:
            alerts.append(
                {
                    "article": row.get("article"),
                    "level": "warning",
                    "text": "Высокая скидка, проверьте маржинальность",
                }
            )
        if not number(row.get("discounted_price") or row.get("price")):
            alerts.append(
                {
                    "article": row.get("article"),
                    "level": "danger",
                    "text": "Не найдена цена",
                }
            )
    return alerts


def acquire_hourly_repricer_lock():
    lock_id = uuid.uuid4().hex
    if cache.add(REPRICER_LOCK_KEY, lock_id, timeout=70 * 60):
        return lock_id
    return ""


def release_hourly_repricer_lock(lock_id):
    if lock_id and cache.get(REPRICER_LOCK_KEY) == lock_id:
        cache.delete(REPRICER_LOCK_KEY)


def fetch_rule_quotes(token, articles, *, scheduled=False):
    """Fetch only enabled IDs, sharing the seller-price request and each storefront."""
    selected = [item.article_id for item in articles]
    if not selected:
        return [], "wb_prices_api", ""
    started = timezone.now()
    rows, _, error = fetch_price_rows(
        token.user, token, {"article_ids": selected}, dom_rows_override=[], fresh=True,
    )
    for row in rows:
        row["seller_checked_at"] = started.isoformat()
    eligible = {str(r["article"]) for r in rows if r.get("seller_price_verified")}
    market_rules = [item for item in articles if item.strategy in market.STRATEGIES and item.article_id in eligible]
    if not market_rules:
        return rows, "wb_prices_api", error
    if scheduled:
        for parent in {item.rule for item in market_rules}:
            RepricerRule.objects.filter(pk=parent.pk).update(market_last_check_at=started)
    seller = resolve_cabinet_dom_seller_id(token) if token.seller_id else ""
    if not seller:
        ids = {item.rule.storefront_id for item in market_rules if item.rule.storefront_id}
        if len(ids) > 1:
            raise ValidationError("У правил одного кабинета разные ID витрин. Проверьте настройки.")
        seller = next(iter(ids), "") or resolve_cabinet_dom_seller_id(token)
    rows = market.collect(token, seller, market_rules, rows)
    return rows, "wb_market", error


def scheduled_articles(token):
    now = timezone.now()
    articles = []
    for rule in token.repricer_rules.filter(is_enabled=True).prefetch_related("article_rules"):
        due = rule.market_interval and (
            not rule.market_last_check_at
            or rule.market_last_check_at + timedelta(hours=rule.market_interval) <= now + timedelta(minutes=1)
        )
        articles.extend(item for item in rule.article_rules.all()
                        if item.is_enabled and (item.strategy not in market.STRATEGIES or due))
    return articles


def hourly_reprice_active_tokens(token_ids=None):
    from api_tokens.models import UserWBToken

    max_tokens = _int_env("WB_REPRICER_MAX_TOKENS", 0)

    tokens = (
        UserWBToken.objects.get_active_tokens()
        .filter(repricer_rules__is_enabled=True, repricer_rules__article_rules__is_enabled=True)
        .select_related("user")
        .distinct()
        .order_by("id")
    )
    if token_ids is not None:
        tokens = tokens.filter(id__in=list(token_ids))
    if max_tokens > 0:
        tokens = tokens[:max_tokens]

    tokens = list(tokens)
    results = []
    deferred_token_ids = []
    for token in tokens:
        if is_demo_token(token):
            results.append({"token_id": token.id, "skipped": "demo"})
            continue

        try:
            active_articles = scheduled_articles(token)
            if not active_articles:
                results.append({"token_id": token.id, "skipped": "not_due"})
                continue
            rows, source, api_error = fetch_rule_quotes(token, active_articles, scheduled=True)
            cache_repricer_rows(token, rows, source=source)
            result = {"token_id": token.id, "rows": len(rows), "source": source}
            if api_error:
                result["api_error"] = api_error
            results.append(result)
        except (WBDOMParserError, WBAPIError) as exc:
            logger.warning("Hourly repricer failed for token %s: %s", token.id, exc)
            results.append({"token_id": token.id, "error": str(exc)})
        except Exception as exc:
            logger.exception("Unexpected hourly repricer error for token %s", token.id)
            results.append({"token_id": token.id, "error": str(exc)})

    return {
        "processed": len(results),
        "deferred_token_ids": deferred_token_ids,
        "results": results,
    }


def decimal_number(value, default="0"):
    try:
        result = Decimal(str(default if value in ("", None) else value))
    except Exception:
        raise ValidationError("Цена, расход и ограничение должны быть числом")
    if not result.is_finite():
        raise ValidationError("Цена, расход и ограничение должны быть конечным числом")
    return result


def sync_repricer_article_rules(rule):
    article_ids = known_articles(rule.user, rule.token)
    existing = {
        item.article_id: item
        for item in rule.article_rules.all()
    }
    missing = [
        RepricerArticleRule(rule=rule, article_id=article_id)
        for article_id in article_ids
        if article_id not in existing
    ]
    if not missing:
        return [existing[article_id] for article_id in article_ids]
    RepricerArticleRule.objects.bulk_create(missing, ignore_conflicts=True, batch_size=400)

    # Preserve rules for temporarily missing articles. WB may omit a card during
    # synchronization; deleting it here would silently erase the seller's limits.
    current = {
        item.article_id: item
        for item in rule.article_rules.all()
    }
    return [current[article_id] for article_id in article_ids if article_id in current]


def serialize_repricer_article_rule(article_rule, names=None):
    names = names or {}
    return {
        "id": article_rule.id,
        "article_id": article_rule.article_id,
        "product_name": names.get(article_rule.article_id, ""),
        "is_enabled": article_rule.is_enabled,
        "strategy": article_rule.strategy,
        "market": article_rule.market,
        "min_price": float(article_rule.min_price),
        "max_price": float(article_rule.max_price),
        "target_margin": float(article_rule.target_margin),
        "price_step": float(article_rule.price_step),
        "max_change_percent": float(article_rule.max_change_percent),
        "keep_discount": article_rule.keep_discount,
        "include_ad_cost": article_rule.include_ad_cost,
        "minimum_profit": float(article_rule.minimum_profit),
        "updated_at": article_rule.updated_at,
    }


def serialize_repricer_rule(rule):
    article_rules = sync_repricer_article_rules(rule)
    names = product_names(rule.user, rule.token)
    return {
        "id": rule.id,
        "token_id": rule.token_id,
        "token_name": rule.token.token_name,
        "name": rule.name,
        "is_enabled": rule.is_enabled,
        "articles": [serialize_repricer_article_rule(item, names) for item in article_rules],
        "last_run_at": rule.last_run_at,
        "storefront_id": rule.storefront_id or (rule.token.seller_id if rule.token.seller_id.isdigit() else ""),
        "storefront_fixed": rule.token.seller_id.isdigit(),
        "market_interval": rule.market_interval,
        "market_last_check_at": rule.market_last_check_at,
        "updated_at": rule.updated_at,
        "pending_uploads": rule.uploads.filter(status__in=("pending", "processing")).count(),
    }


def serialize_repricer_log(log):
    return {
        "id": log.id,
        "article_id": log.article_id,
        "old_price": float(log.old_price),
        "new_price": float(log.new_price),
        "old_base_price": float(log.old_base_price),
        "new_base_price": float(log.new_base_price),
        "discount": float(log.discount),
        "decision": log.decision,
        "metrics": log.metrics or {},
        "status": log.status,
        "upload_id": log.upload_id,
        "wb_upload_id": log.upload.external_id if log.upload_id else "",
        "error": log.error,
        "created_at": log.created_at,
    }


def get_or_create_repricer_rule(user, token, *, sync=True):
    rule, _ = RepricerRule.objects.get_or_create(user=token.user, token=token, name="Репрайсер WB")
    if sync:
        sync_repricer_article_rules(rule)
    return rule


def boolean_value(value, default=False):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def update_repricer_rule(rule, data, *, persist=True):
    requested_articles = data.get("articles") or []
    if not isinstance(requested_articles, list):
        raise ValidationError("Список настроек товаров имеет неверный формат")

    valid_strategies = {choice[0] for choice in RepricerArticleRule.STRATEGY_CHOICES}
    with transaction.atomic():
        rule = RepricerRule.objects.select_for_update().select_related("user", "token").get(pk=rule.pk)
        if persist:
            article_rules = {item.article_id: item for item in sync_repricer_article_rules(rule)}
        else:
            existing = {item.article_id: item for item in rule.article_rules.all()}
            article_rules = {sku: existing.get(sku) or RepricerArticleRule(rule=rule, article_id=sku)
                             for sku in known_articles(rule.user, rule.token)}
            rule._preview_articles = list(article_rules.values())
        projected_enabled = {item.article_id for item in article_rules.values() if item.is_enabled}
        fixed_seller = rule.token.seller_id if rule.token.seller_id.isdigit() else ""
        storefront = str(data.get("storefront_id", rule.storefront_id) or "").strip()
        if storefront:
            seller_page_url(storefront)
            if fixed_seller and fixed_seller != storefront:
                raise ValidationError("ID витрины не соответствует выбранному кабинету")
        rule.storefront_id = "" if fixed_seller else storefront
        own_seller = fixed_seller or storefront
        prepared = []
        for item in requested_articles:
            if not isinstance(item, dict):
                continue
            article_id = str(item.get("article_id") or "").strip()
            article_rule = article_rules.get(article_id)
            if not article_rule:
                continue
            enabled = boolean_value(item.get("is_enabled"), article_rule.is_enabled)
            if enabled:
                projected_enabled.add(article_id)
            else:
                projected_enabled.discard(article_id)

            strategy = item.get("strategy") or article_rule.strategy
            if strategy not in valid_strategies:
                raise ValidationError(f"Для артикула {article_id} выбрана неизвестная стратегия")
            min_price = max(Decimal("0"), decimal_number(item.get("min_price"), article_rule.min_price))
            max_price = max(Decimal("0"), decimal_number(item.get("max_price"), article_rule.max_price))
            if min_price and max_price and max_price < min_price:
                raise ValidationError(f"У артикула {article_id} максимальная цена меньше минимальной")
            step = decimal_number(item.get("price_step"), article_rule.price_step)
            if min_price >= 10**10 or max_price >= 10**10:
                raise ValidationError("Границы цены должны быть меньше 10 млрд ₽")
            if step < Decimal("0.01") or step >= 10**10 or step != step.quantize(Decimal("0.01")):
                raise ValidationError("Проверьте шаг цены")
            config = market.normalize(
                strategy, item.get("market", article_rule.market), article=article_id,
                own_seller=own_seller, step=step, floor=min_price, ceiling=max_price, enabled=enabled,
            )
            prepared.append(
                (
                    article_rule,
                    {
                        "is_enabled": enabled,
                        "strategy": strategy,
                        "market": config,
                        "min_price": min_price,
                        "max_price": max_price,
                        "target_margin": max(
                            Decimal("0"),
                            min(Decimal("95"), decimal_number(item.get("target_margin"), article_rule.target_margin)),
                        ),
                        "price_step": step,
                        "max_change_percent": max(
                            Decimal("0.01"),
                            min(
                                Decimal("80"),
                                decimal_number(item.get("max_change_percent"), article_rule.max_change_percent),
                            ),
                        ),
                        "keep_discount": boolean_value(item.get("keep_discount"), article_rule.keep_discount),
                        "include_ad_cost": boolean_value(item.get("include_ad_cost"), article_rule.include_ad_cost),
                        "minimum_profit": max(
                            Decimal("0"), decimal_number(item.get("minimum_profit"), article_rule.minimum_profit)
                        ),
                    },
                )
            )

        enabled_limit = plan_limit(rule.user, "repricer_skus", default=0, token=rule.token)
        if enabled_limit is not None and len(projected_enabled) > enabled_limit:
            raise ValidationError(f"Тариф разрешает включить репрайсер максимум для {enabled_limit} товаров")

        interval = str(data.get("market_interval", rule.market_interval))
        if interval not in {str(n) for n in market.INTERVALS}:
            raise ValidationError("Выберите интервал проверки витрин")
        rule.market_interval = int(interval)
        rule.name = str(data.get("name") or rule.name).strip()[:120]
        rule.is_enabled = boolean_value(data.get("is_enabled"), rule.is_enabled)
        if rule.is_enabled and not projected_enabled:
            raise ValidationError("Перед включением репрайсера выберите хотя бы один товар")
        if persist:
            rule.save(update_fields=["name", "is_enabled", "storefront_id", "market_interval", "updated_at"])

        update_fields = [
            "is_enabled",
            "strategy",
            "market",
            "min_price",
            "max_price",
            "target_margin",
            "price_step",
            "max_change_percent",
            "keep_discount",
            "include_ad_cost",
            "minimum_profit",
            "updated_at",
        ]
        for article_rule, values in prepared:
            if all(getattr(article_rule, field) == value for field, value in values.items()):
                continue
            for field, value in values.items():
                setattr(article_rule, field, value)
            if persist:
                article_rule.save(update_fields=update_fields)
    return rule


def latest_repricer_logs(user, limit=30, *, token=None):
    tokens = [token] if token else get_accessible_wb_tokens(user)
    return [
        serialize_repricer_log(log)
        for log in RepricerLog.objects.filter(token__in=tokens).select_related("token", "rule", "upload").order_by("-created_at")[:limit]
    ]


def cost_map_for_articles(user, article_ids, token=None):
    tokens = [token] if token else list(get_accessible_wb_tokens(user))
    if len(tokens) != 1:
        return {}
    token = tokens[0]
    resolver = CostResolver(tokens)
    costs = [resolver.get(token.id, article, timezone.localdate()) for article in article_ids]
    result = {}
    for cost in costs:
        if cost is None:
            continue
        result[str(cost.article_number)] = {
            "direct_cost": cost.direct_unit_cost,
            "wb_cost": cost.wb_unit_cost,
            "tax_rate": cost.tax_rate,
            "commission_rate": cost.wb_commission_rate,
            "ad_cost": None,
        }

    date_from = timezone.localdate() - timedelta(days=30)
    ad_rows = (
        Statics.objects.filter(token=token, article_number_WB__in=article_ids, date__gte=date_from)
        .values("article_number_WB")
        .annotate(ad_spend=Sum("adv_expenses"), buyouts=Sum("buyouts_num"),
                  row_count=Count("id"), ad_count=Count("adv_expenses"), buyout_count=Count("buyouts_num"),
                  verified_count=Count("id", filter=Q(ad_spend_source="wb_campaign_sku")))
    )
    for row in ad_rows:
        article = str(row["article_number_WB"])
        if article not in result:
            continue
        if (row["ad_count"] != row["row_count"] or row["buyout_count"] != row["row_count"]
                or row["verified_count"] != row["row_count"]):
            continue
        buyouts = row.get("buyouts")
        if buyouts:
            result[article]["ad_cost"] = Decimal(str(row["ad_spend"])) / Decimal(str(buyouts))
        elif row["ad_spend"] == 0:
            result[article]["ad_cost"] = Decimal("0")
    return result


def clamp_price(value, rule):
    price = max(Decimal("1"), value)
    if rule.min_price:
        price = max(rule.min_price, price)
    if rule.max_price:
        price = min(rule.max_price, price)
    return price


def limit_price_change(old_price, new_price, max_change_percent):
    if old_price <= 0:
        return new_price
    max_delta = old_price * max_change_percent / Decimal("100")
    if new_price > old_price + max_delta:
        return old_price + max_delta
    if new_price < old_price - max_delta:
        return old_price - max_delta
    return new_price


def decide_reprice(row, rule, costs):
    article = str(row.get("article") or "")
    dom_price = decimal_number(row.get("discounted_price") or row.get("price"))
    seller_verified = boolean_value(row.get("seller_price_verified"), False)
    old_price = decimal_number(row.get("seller_discounted_price") or dom_price)
    old_base_price = decimal_number(row.get("seller_base_price") or row.get("price") or old_price)
    discount = decimal_number(
        row.get("seller_discount") if row.get("seller_discount") is not None else row.get("discount")
    )
    old_discount = discount
    cost_info = costs.get(article) or {}
    if not isinstance(cost_info, dict):
        cost_info = {"direct_cost": cost_info}
    direct_cost = decimal_number(cost_info.get("direct_cost"))
    wb_cost = decimal_number(cost_info.get("wb_cost"))
    ad_cost = (
        decimal_number(cost_info.get("ad_cost"))
        if getattr(rule, "include_ad_cost", False)
        else Decimal("0")
    )
    fixed_cost = direct_cost + wb_cost + ad_cost
    tax_rate = decimal_number(cost_info.get("tax_rate"))
    commission_rate = decimal_number(cost_info.get("commission_rate"))
    decision = "hold"

    if old_price <= 0:
        return {
            "article_id": article,
            "old_price": old_price,
            "new_price": old_price,
            "old_base_price": old_base_price,
            "new_base_price": old_base_price,
            "discount": discount,
            "decision": "Не найдена текущая цена продавца" if rule.strategy in market.STRATEGIES else "skip: current price not found",
            "metrics": {"fixed_cost": float(fixed_cost), "seller_price_verified": seller_verified},
            "status": "skipped",
        }

    if not seller_verified:
        return {
            "article_id": article,
            "old_price": old_price.quantize(Decimal("0.01")),
            "new_price": old_price.quantize(Decimal("0.01")),
            "old_base_price": old_base_price.quantize(Decimal("0.01")),
            "new_base_price": old_base_price.quantize(Decimal("0.01")),
            "discount": discount.quantize(Decimal("0.01")),
            "decision": ("blocked: у размеров разные цены; требуется отдельное управление размерами"
                         if row.get("size_prices_differ") else "blocked: цена продавца не подтверждена Prices API"),
            "metrics": {
                "dom_price": float(dom_price),
                "seller_price_verified": False,
                "source": row.get("status") or "WB DOM",
            },
            "status": "skipped",
        }

    target_price = old_price
    if getattr(rule, "include_ad_cost", False) and cost_info.get("ad_cost") is None:
        return {
            "article_id": article, "old_price": old_price, "new_price": old_price,
            "old_base_price": old_base_price, "new_base_price": old_base_price,
            "old_discount": old_discount, "discount": old_discount,
            "decision": "blocked: недостаточно данных для рекламных расходов на выкуп", "status": "skipped",
            "metrics": {"seller_price_verified": seller_verified, "ad_cost": None},
        }
    market_metrics = {}
    if rule.strategy in market.STRATEGIES:
        goal, reason, market_metrics = market.target(row, rule, old_price)
        if (not row.get("seller_discounted_price") or not row.get("seller_base_price")
                or row.get("size_prices_differ") or not 0 <= discount <= 95
                or abs(old_base_price * (1 - discount / 100) - old_price) > 1):
            goal, reason = None, "Проверьте цену, скидку и размеры в кабинете WB"
        if goal is None:
            return {
                "article_id": article, "old_price": old_price, "new_price": old_price,
                "old_base_price": old_base_price, "new_base_price": old_base_price,
                "old_discount": old_discount, "discount": old_discount, "status": "skipped",
                "decision": reason, "metrics": {**market_metrics, "seller_price_verified": True},
            }
        target_price, decision = goal, reason
    elif rule.strategy == "corridor":
        if rule.min_price and old_price < rule.min_price:
            target_price = rule.min_price
            decision = "increase to min corridor"
        elif rule.max_price and old_price > rule.max_price:
            target_price = rule.max_price
            decision = "decrease to max corridor"
    elif rule.strategy == "raise_to_max":
        ceiling = rule.max_price or old_price
        target_price = min(ceiling, old_price + rule.price_step)
        decision = "increase toward max"
    elif rule.strategy == "target_margin":
        if article in costs:
            variable_rate = (tax_rate + commission_rate) / Decimal("100")
            target_margin_rate = rule.target_margin / Decimal("100")
            margin_denominator = Decimal("1") - variable_rate - target_margin_rate
            profit_denominator = Decimal("1") - variable_rate
            if margin_denominator <= 0 or profit_denominator <= 0:
                return {
                    "article_id": article,
                    "old_price": old_price.quantize(Decimal("0.01")),
                    "new_price": old_price.quantize(Decimal("0.01")),
                    "old_base_price": old_base_price.quantize(Decimal("0.01")),
                    "new_base_price": old_base_price.quantize(Decimal("0.01")),
                    "discount": discount.quantize(Decimal("0.01")),
                    "decision": "blocked: сумма комиссии, налога и маржи достигает 100%",
                    "metrics": {"seller_price_verified": True},
                    "status": "skipped",
                }
            margin_price = fixed_cost / margin_denominator
            minimum_profit_price = (
                fixed_cost + max(decimal_number(getattr(rule, "minimum_profit", 0)), Decimal("0"))
            ) / profit_denominator
            target_price = max(margin_price, minimum_profit_price)
            decision = "align to target margin"
        else:
            return {
                "article_id": article,
                "old_price": old_price.quantize(Decimal("0.01")),
                "new_price": old_price.quantize(Decimal("0.01")),
                "old_base_price": old_base_price.quantize(Decimal("0.01")),
                "new_base_price": old_base_price.quantize(Decimal("0.01")),
                "discount": discount.quantize(Decimal("0.01")),
                "decision": "blocked: заполните расходы товара в юнит-экономике",
                "metrics": {"seller_price_verified": True},
                "status": "skipped",
            }

    minimum_profit = max(decimal_number(getattr(rule, "minimum_profit", 0)), Decimal("0"))
    enforce_profit = rule.strategy == "target_margin" or minimum_profit > 0
    lower = max(Decimal("1"), decimal_number(rule.min_price))
    upper = decimal_number(rule.max_price) or Decimal("Infinity")
    max_delta = old_price * decimal_number(rule.max_change_percent) / 100
    lower = max(lower, old_price - max_delta)
    upper = min(upper, old_price + max_delta)
    blocked = ""
    if enforce_profit:
        if article not in costs:
            blocked = "blocked: product costs are missing"
        elif tax_rate + commission_rate >= 100:
            blocked = "blocked: tax and commission reach 100%"
        else:
            lower = max(lower, (fixed_cost + minimum_profit) / (1 - (tax_rate + commission_rate) / 100))
    if rule.keep_discount and 0 < discount <= 95:
        discount = discount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    else:
        discount = Decimal("0")
    discount_factor = Decimal("1") - discount / 100
    # WB accepts integer base prices and discounts. Check the exact submitted price.
    minimum_base = (lower / discount_factor).quantize(Decimal("1"), rounding=ROUND_CEILING)
    maximum_base = (upper / discount_factor).quantize(Decimal("1"), rounding=ROUND_FLOOR)
    if minimum_base > maximum_base:
        blocked = blocked or "blocked: price limits, maximum change and minimum profit are incompatible"
    if blocked:
        projected_profit = unit_profit(old_price, fixed_cost, tax_rate, commission_rate)
        return {
            "article_id": article, "old_price": old_price, "new_price": old_price,
            "old_base_price": old_base_price, "new_base_price": old_base_price,
            "old_discount": old_discount, "discount": old_discount,
            "decision": blocked, "status": "skipped",
            "metrics": {**market_metrics, "seller_price_verified": seller_verified, "projected_profit": float(projected_profit),
                        "minimum_profit": float(minimum_profit), "constraint_violated": True},
        }
    ideal = (target_price / discount_factor).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP if market_metrics else ROUND_CEILING)
    new_base_price = max(minimum_base, min(maximum_base, ideal))
    target_price = new_base_price * discount_factor
    changed = new_base_price != old_base_price or discount != old_discount
    if market_metrics:
        forecast = decimal_number(market_metrics["wallet_current"]) * target_price / old_price
        market_metrics.update(
            wallet_estimate=float(forecast.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)),
            constrained=ideal != new_base_price,
            costs_available=article in costs,
        )
        if not changed:
            decision = "Цена остаётся прежней с учётом округления и границ"
        elif ideal != new_base_price:
            decision += " · ограничено коридором, прибылью или пределом изменения"
    elif not changed:
        decision = "hold: inside limits"
    projected_profit = unit_profit(target_price, fixed_cost, tax_rate, commission_rate)
    margin_percent = (projected_profit / target_price * 100) if target_price else Decimal("0")
    target_margin_achieved = None
    if rule.strategy == "target_margin":
        target_margin_achieved = margin_percent >= rule.target_margin
        if not target_margin_achieved:
            decision = ("step toward target margin: target not reached within limits" if changed
                        else "hold: target margin cannot be reached within limits")
    return {
        "article_id": article,
        "old_price": old_price.quantize(Decimal("0.01")),
        "new_price": target_price.quantize(Decimal("0.01")),
        "old_base_price": old_base_price.quantize(Decimal("0.01")),
        "new_base_price": new_base_price,
        "old_discount": old_discount.quantize(Decimal("0.01")),
        "discount": discount.quantize(Decimal("0.01")),
        "decision": decision,
        "metrics": {
            "costs_available": article in costs,
            "direct_cost": float(direct_cost),
            "wb_cost": float(wb_cost),
            "ad_cost": float(ad_cost),
            "fixed_cost": float(fixed_cost),
            "tax_rate": float(tax_rate),
            "commission_rate": float(commission_rate),
            "projected_profit": float(projected_profit),
            "margin_percent": float(margin_percent),
            "target_margin_achieved": target_margin_achieved,
            **market_metrics,
            "dom_price": market_metrics.get("wallet_current") if market_metrics else (
                float(dom_price) if row.get("status") != "WB Prices API" else None
            ),
            "seller_price_verified": seller_verified,
            "source": row.get("status") or "WB DOM",
        },
        "status": "preview" if changed else "skipped",
    }


def build_price_upload_payload(decisions):
    data = []
    for item in decisions:
        article = str(item["article_id"])
        if not article.isdigit() or item.get("status") == "skipped":
            continue
        if (
            item.get("old_discount") is not None
            and decimal_number(item.get("new_base_price")) == decimal_number(item.get("old_base_price"))
            and decimal_number(item.get("discount")) == decimal_number(item.get("old_discount"))
        ):
            continue
        if decimal_number(item["new_base_price"]) <= 0:
            continue
        data.append(
            {
                "nmID": int(article),
                "price": int(decimal_number(item["new_base_price"]).quantize(Decimal("1"), rounding=ROUND_CEILING)),
                "discount": int(decimal_number(item["discount"]).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
            }
        )
    return {"data": data}


def _json_decision(item):
    result = {}
    for key, value in item.items():
        if isinstance(value, Decimal):
            result[key] = float(value)
        elif isinstance(value, dict):
            result[key] = {
                nested_key: float(nested_value) if isinstance(nested_value, Decimal) else nested_value
                for nested_key, nested_value in value.items()
            }
        else:
            result[key] = value
    return result


def _extract_upload_id(payload):
    if not isinstance(payload, dict):
        return ""
    for key in ("uploadID", "uploadId", "upload_id", "id", "taskId", "taskID"):
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    for key in ("data", "result"):
        nested = _extract_upload_id(payload.get(key))
        if nested:
            return nested
    return ""


@locked_write("repricer")
def upload_reprice_task(rule, decisions):
    payload = build_price_upload_payload(decisions)
    if not payload["data"]:
        return {"skipped": "no valid prices"}
    response = wb_request(
        "POST",
        UPLOAD_PRICES_URL,
        rule.token.wb_api_token,
        json=payload,
        timeout=40,
        expected=(200,),
        use_cache=False,
        max_retries=1,
    )
    upload = RepricerUpload.objects.create(
        user=rule.user,
        token=rule.token,
        rule=rule,
        external_id=_extract_upload_id(response),
        status="pending",
        payload=payload,
        decisions=[_json_decision(item) for item in decisions if item.get("status") != "skipped"],
        response=response if isinstance(response, dict) else {"response": response},
    )
    return {"response": response, "upload": upload}


def _price_retry_after(exc):
    payload = exc.payload if isinstance(exc.payload, dict) else {}
    try:
        return max(1, int(payload.get("retry_after") or 900)) + 1
    except (ValueError, TypeError):
        return 901


def fetch_reprice_upload_history(upload):
    if not upload.external_id:
        return {}
    try:
        return wb_request(
            "GET",
            UPLOAD_HISTORY_URL,
            upload.token.wb_api_token,
            params={"uploadID": upload.external_id},
            timeout=30,
            expected=(200,),
            cache_ttl=0,
            use_cache=False,
        )
    except WBAPIError as exc:
        logger.info("WB upload history is not ready for upload %s: %s", upload.id, exc)
        if exc.status_code == 429:
            return {"error": str(exc), "retry_after": _price_retry_after(exc)}
        return {"error": str(exc)}


def fetch_reprice_upload_goods(upload):
    if not upload.external_id:
        return {}
    try:
        return wb_request(
            "GET",
            UPLOAD_GOODS_URL,
            upload.token.wb_api_token,
            params={"uploadID": upload.external_id, "limit": 1000, "offset": 0},
            timeout=30,
            expected=(200,),
            cache_ttl=0,
            use_cache=False,
        )
    except WBAPIError as exc:
        logger.info("WB upload goods are not ready for upload %s: %s", upload.id, exc)
        if exc.status_code == 429:
            return {"error": str(exc), "retry_after": _price_retry_after(exc)}
        return {"error": str(exc)}


def _history_goods(payload):
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("listGoods", "goods", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    for key in ("data", "result"):
        items = _history_goods(payload.get(key))
        if items:
            return items
    return []


def verify_reprice_upload(upload):
    """Verify seller-side values after WB has asynchronously processed an upload."""

    expected = {
        str(item.get("article_id")): item
        for item in upload.decisions or []
        if str(item.get("article_id") or "").isdigit()
    }
    if not expected:
        return {"complete": True, "status": "failed", "verified": [], "failed": [], "error": "Нет товаров"}

    # All Prices methods share one Basic slot. Keep completed read stages
    # only while a later request is rate-limited. Never cache the final price.
    previous = (getattr(upload, "response", None) or {}).get("verification") or {}
    resume = previous.get("resume")
    history = previous.get("history", {}) if resume in {"goods", "prices"} else fetch_reprice_upload_history(upload)
    goods_history = previous.get("goods_history", {}) if resume == "prices" else {}
    if isinstance(history, dict) and history.get("retry_after"):
        return {"complete": False, "status": "processing", "verified": [],
                "error": history["error"], "retry_after": history["retry_after"]}
    if resume != "prices":
        goods_history = fetch_reprice_upload_goods(upload)
    if isinstance(goods_history, dict) and goods_history.get("retry_after"):
        return {"complete": False, "status": "processing", "verified": [],
                "error": goods_history["error"], "retry_after": goods_history["retry_after"],
                "history": history, "resume": "goods"}
    rejected = []
    quarantined = []
    for item in _history_goods(goods_history):
        article = str(item.get("nmID") or item.get("nmId") or item.get("nm_id") or "")
        if article not in expected:
            continue
        error_text = str(
            item.get("errorText")
            or item.get("error")
            or item.get("statusText")
            or ""
        ).strip()
        status_text = str(item.get("status") or "").strip()
        combined = f"{status_text} {error_text}".lower()
        if "quarantine" in combined or "карантин" in combined:
            quarantined.append({"article_id": article, "error": error_text or status_text})
        elif error_text:
            rejected.append({"article_id": article, "error": error_text})
    try:
        # dict_keys is not an article list for split_articles. Verification must
        # query concrete IDs and bypass a cached snapshot from before the write.
        rows = fetch_wb_prices_api_rows(upload.token, list(expected), fresh=True)
    except WBAPIError as exc:
        return {
            "complete": False,
            "status": "processing",
            "verified": [],
            "failed": [],
            "history": history,
            "goods_history": goods_history,
            **({"resume": "prices", "retry_after": _price_retry_after(exc)} if exc.status_code == 429 else {}),
            "error": str(exc),
        }

    actual = {str(row.get("article")): row for row in rows}
    verified = []
    pending = []
    rejected_ids = {item["article_id"] for item in rejected}
    quarantined_ids = {item["article_id"] for item in quarantined}
    for article, decision in expected.items():
        if article in rejected_ids or article in quarantined_ids:
            continue
        row = actual.get(article)
        if not row:
            pending.append({"article_id": article, "error": "Товар ещё не появился в проверке WB"})
            continue
        expected_base = Decimal(str(decision.get("new_base_price") or 0)).quantize(
            Decimal("1"), rounding=ROUND_CEILING
        )
        actual_base = Decimal(str(row.get("seller_base_price") or row.get("price") or 0)).quantize(Decimal("1"))
        expected_discount = Decimal(str(decision.get("discount") or 0)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        actual_discount = Decimal(str(row.get("seller_discount") or row.get("discount") or 0)).quantize(Decimal("1"))
        status_text = str(row.get("status") or "").lower()
        if "quarantine" in status_text or "карантин" in status_text:
            quarantined.append({"article_id": article, "error": row.get("status")})
        elif actual_base == expected_base and actual_discount == expected_discount:
            verified.append(article)
        else:
            pending.append(
                {
                    "article_id": article,
                    "expected_price": float(expected_base),
                    "actual_price": float(actual_base),
                    "expected_discount": float(expected_discount),
                    "actual_discount": float(actual_discount),
                }
            )

    accounted = len(verified) + len(rejected) + len(quarantined)
    if quarantined and accounted == len(expected):
        status = "quarantine"
        complete = True
    elif len(verified) == len(expected):
        status = "applied"
        complete = True
    elif accounted == len(expected):
        status = "partial" if verified else "failed"
        complete = True
    else:
        status = "processing"
        complete = False
    return {
        "complete": complete,
        "status": status,
        "verified": verified,
        "pending": pending,
        "rejected": rejected,
        "quarantined": quarantined,
        "history": history,
        "goods_history": goods_history,
    }


def run_repricer_rule(rule, *, dry_run=True, prepared=None, use_cached_prices=False):
    preview_rules = getattr(rule, "_preview_articles", None)
    if preview_rules is not None and not dry_run:
        raise ValidationError("Нельзя применять черновик")
    source = sync_repricer_article_rules(rule) if preview_rules is None else preview_rules
    article_rules = [item for item in source if item.is_enabled]
    article_ids = [item.article_id for item in article_rules]
    if not article_rules:
        return {
            "decisions": [],
            "status": "skipped",
            "external_error": "В токене нет включённых артикулов для репрайсера",
        }

    if prepared is not None:
        decisions = list(prepared.get("decisions") or [])
        price_source = prepared.get("price_source") or "wb_dom"
        price_source_error = prepared.get("price_source_error") or ""
        if prepared.get("status") == "skipped" or not decisions:
            return {
                "decisions": [],
                "status": "skipped",
                "external_error": prepared.get("external_error") or "Нет цен для применения",
                "price_source": price_source,
                "price_source_error": price_source_error,
            }
    else:
        cached = get_cached_repricer_rows(rule.token) if use_cached_prices else None
        if cached:
            rows = list(cached.get("rows") or [])
            price_source = cached.get("source") or "wb_dom"
            price_source_error = ""
        elif use_cached_prices:
            return {
                "decisions": [],
                "status": "skipped",
                "external_error": "Нет обновлённых цен после пакетного прохода",
                "price_source": "wb_dom",
                "price_source_error": "scheduled_price_cache_missing",
            }
        else:
            rows, price_source, price_source_error = fetch_rule_quotes(rule.token, article_rules)
        row_map = {str(row.get("article")): row for row in rows}
        costs = cost_map_for_articles(rule.user, article_ids, token=rule.token)
        decisions = []
        for article_rule in article_rules:
            article = article_rule.article_id
            row = row_map.get(article) or {"article": article, "status": "not_found"}
            if use_cached_prices and article_rule.strategy in market.STRATEGIES and not row.get("market"):
                continue
            decisions.append(decide_reprice(row, article_rule, costs))

    decisions = CommercialGuard(rule.token).apply(decisions, "repricer")
    for item in decisions:
        metrics = item.get("metrics") or {}
        if item.get("status") == "skipped" and "wallet_current" in metrics:
            metrics["wallet_estimate"] = metrics["wallet_current"]
    if not dry_run:
        if prepared and prepared.get("rule_version") and prepared["rule_version"] != rule.updated_at.isoformat():
            raise ValidationError("Правило изменилось. Обновите предпросмотр.")
        if not RepricerRule.objects.filter(pk=rule.pk, updated_at=rule.updated_at).exists():
            raise ValidationError("Правило изменилось. Обновите предпросмотр.")
        if rule.uploads.filter(status__in=("pending", "processing")).exists():
            raise ValidationError("WB ещё проверяет предыдущую отправку. Дождитесь подтверждения.")
        for item in decisions:
            if item.get("status") == "skipped":
                continue
            metrics = item.get("metrics") or {}
            if metrics.get("strategy") in market.STRATEGIES:
                measured = metrics.get("storefront") or {}
                times = [metrics.get("seller_checked_at"), (measured.get("wallet") or {}).get("observed_at")]
                times.extend(peer.get("observed_at") for peer in measured.get("peers", []))
                if not all(market.fresh(value, timezone.now()) for value in times):
                    raise ValidationError("Цены устарели. Обновите предпросмотр.")
    status = "preview" if dry_run else "processing"
    external_error = ""
    upload = None
    if not any(item.get("status") != "skipped" for item in decisions):
        status = "skipped"
        external_error = "Нет безопасных изменений для отправки в WB"
    elif not dry_run and rule.is_enabled and not is_demo_token(rule.token):
        try:
            upload_result = upload_reprice_task(rule, decisions)
            if upload_result.get("skipped"):
                status = "skipped"
                external_error = "Нет безопасных изменений для отправки в WB"
            else:
                upload = upload_result.get("upload")
        except WBAPIError as exc:
            status = "error"
            external_error = str(exc)
    elif not dry_run and rule.is_enabled and is_demo_token(rule.token):
        status = "applied"
    elif not dry_run and not rule.is_enabled:
        status = "skipped"
        external_error = "Rule is disabled"

    for item in decisions if preview_rules is None else []:
        item_status = item.get("status") if item.get("status") == "skipped" else status
        RepricerLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            upload=upload,
            article_id=item["article_id"],
            old_price=item["old_price"],
            new_price=item["new_price"],
            old_base_price=item["old_base_price"],
            new_base_price=item["new_base_price"],
            discount=item["discount"],
            decision=item["decision"],
            metrics=item["metrics"],
            status=item_status,
            error=external_error,
        )

    rule.last_run_at = timezone.now()
    # Do not let a long measurement overwrite a newer settings revision.
    version = RepricerRule.objects.filter(pk=rule.pk, updated_at=rule.updated_at)
    unchanged = version.exists() if dry_run else version.update(last_run_at=rule.last_run_at)
    if dry_run and not unchanged:
        raise ValidationError("Пока шёл расчёт, настройки изменились. Обновите предпросмотр.")
    return {
        "decisions": [
            {
                **item,
                "old_price": float(item["old_price"]),
                "new_price": float(item["new_price"]),
                "old_base_price": float(item["old_base_price"]),
                "new_base_price": float(item["new_base_price"]),
                "discount": float(item["discount"]),
            }
            for item in decisions
        ],
        "status": status,
        "external_error": external_error,
        "price_source": price_source,
        "price_source_error": price_source_error,
        "rule_version": rule.updated_at.isoformat(),
        "upload_id": upload.id if upload else None,
        "wb_upload_id": upload.external_id if upload else "",
        "confirmation_pending": status == "processing",
    }


def process_enabled_repricer_rules(token_ids=None):
    from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run

    results = []
    rules = RepricerRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    if token_ids is not None:
        rules = rules.filter(token_id__in=list(token_ids))
    for rule in rules:
        try:
            policy = policy_for_token(rule.token, "repricer")
            preview = run_repricer_rule(rule, dry_run=True, use_cached_prices=True)
            if preview.get("status") == "skipped" or not preview.get("decisions"):
                results.append(
                    {
                        "rule_id": rule.id,
                        "status": "skipped",
                        "decisions": 0,
                        "error": preview.get("external_error") or "Нет цен для применения",
                    }
                )
                continue
            if policy.dry_run_by_default:
                for item in preview.get("decisions", []):
                    record_automation_run(
                        policy,
                        actor=rule.user,
                        entity_id=item.get("article_id"),
                        before={"price": item.get("old_price"), "base_price": item.get("old_base_price")},
                        after={"price": item.get("new_price"), "base_price": item.get("new_base_price")},
                        reason=f"{item.get('decision', 'scheduled repricer')} · политика preview-only",
                        status="preview" if item.get("status") != "skipped" else "blocked",
                    )
                results.append(
                    {"rule_id": rule.id, "status": "preview", "decisions": len(preview.get("decisions", []))}
                )
                continue
            entity_changes = [
                {
                    "entity_id": item.get("article_id"),
                    "percent": abs(item["new_price"] - item["old_price"]) / item["old_price"] * 100,
                }
                for item in preview.get("decisions", [])
                if item.get("old_price") and item.get("status") != "skipped"
            ]
            ensure_automation_allowed(
                policy,
                dry_run=False,
                change_percent=max((item["percent"] for item in entity_changes), default=0),
                entity_changes=entity_changes,
                target_values=[
                    item.get("new_price")
                    for item in preview.get("decisions", [])
                    if item.get("status") != "skipped"
                ],
            )
            result = run_repricer_rule(rule, dry_run=False, prepared=preview)
            confirmed = result.get("status") == "applied"
            pending = result.get("status") == "processing"
            automation_run_ids = []
            for item in result.get("decisions", []):
                skipped = item.get("status") == "skipped"
                run = record_automation_run(
                    policy,
                    actor=rule.user,
                    entity_id=item.get("article_id"),
                    before={"price": item.get("old_price"), "base_price": item.get("old_base_price"), "discount": item.get("old_discount", item.get("discount"))},
                    after={"price": item.get("new_price"), "base_price": item.get("new_base_price"), "discount": item.get("discount")},
                    reason=item.get("decision", "scheduled repricer"),
                    status="blocked" if skipped else "pending" if pending else "applied" if confirmed else "error",
                    can_rollback=confirmed and not skipped,
                )
                if pending and not skipped:
                    automation_run_ids.append(run.id)
            if result.get("upload_id"):
                upload = RepricerUpload.objects.get(pk=result["upload_id"])
                upload.automation_run_ids = automation_run_ids
                upload.save(update_fields=["automation_run_ids", "updated_at"])
                from .tasks import reconcile_repricer_upload

                reconcile_repricer_upload.apply_async(args=[upload.id], countdown=15, queue="automation")
            results.append({"rule_id": rule.id, "status": result.get("status"), "decisions": len(result.get("decisions", []))})
        except AutomationBlocked as exc:
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except Exception as exc:
            logger.exception("Repricer rule %s failed", rule.id)
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
