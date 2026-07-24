import logging
import os
import uuid
from collections import Counter
from decimal import Decimal

import requests
from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from common.wb_api import WBAPIError, get_accessible_wb_tokens, is_demo_token, number, resolve_wb_seller_id, wb_request
from common.wb_dom_parser import (
    DEFAULT_USER_AGENT,
    WBDOMParserError,
    parse_wb_dom_prices,
    parse_wb_dom_prices_batch,
)
from accounts.entitlements import plan_limit
from catalog.services import normalized_article_ids
from statistics_app.models import Statics
from unit_economics.models import ProductCost

from .models import RepricerArticleRule, RepricerLog, RepricerRule


logger = logging.getLogger("price_tools")

GOODS_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"
PUBLIC_CARD_DETAIL_URL = "https://card.wb.ru/cards/v4/detail"
UPLOAD_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/upload/task"
PRICE_CACHE_TIMEOUT = int(os.getenv("WB_REPRICER_CACHE_TTL", "3600"))
REPRICER_LOCK_KEY = "price_tools:hourly_repricer:lock"
_DOM_ROWS_UNSET = object()


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return int(default)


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
    rows = (
        Statics.objects.filter(token=token)
        .exclude(product_name="")
        .order_by("-date")
        .values("article_number_WB", "product_name")
    )
    names = {}
    for row in rows:
        article = str(row["article_number_WB"])
        names.setdefault(article, row.get("product_name") or "")
    return names


def resolve_cabinet_dom_seller_id(token):
    saved_seller_id = str(getattr(token, "seller_id", "") or "").strip()
    if not saved_seller_id:
        try:
            saved_seller_id = str(resolve_wb_seller_id(token) or "").strip()
        except WBAPIError as exc:
            logger.warning("Could not resolve WB seller from token %s: %s", token.id, exc)
    if saved_seller_id.isdigit():
        return saved_seller_id

    article_ids = [str(article).strip() for article in normalized_article_ids(token)[:10] if str(article).strip()]
    if not article_ids:
        return ""
    try:
        response = requests.get(
            PUBLIC_CARD_DETAIL_URL,
            params={
                "appType": 1,
                "curr": "rub",
                "dest": -1257786,
                "spp": 30,
                "lang": "ru",
                "nm": ";".join(article_ids),
            },
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=15,
        )
        response.raise_for_status()
        products = response.json().get("products") or []
    except (requests.RequestException, ValueError, AttributeError) as exc:
        logger.warning("Could not resolve public WB seller for token %s: %s", token.id, exc)
        return ""

    seller_ids = [
        str(product.get("supplierId") or "").strip()
        for product in products
        if str(product.get("supplierId") or "").strip().isdigit()
    ]
    return Counter(seller_ids).most_common(1)[0][0] if seller_ids else ""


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
    seller_id = resolve_cabinet_dom_seller_id(token)
    if not seller_id:
        raise WBDOMParserError("cabinet_seller_not_found")

    parsed_rows = parse_wb_dom_prices(seller_id=seller_id)
    return serialize_dom_price_rows(user, token, parsed_rows)


def fetch_wb_prices_api_rows(token, article_ids=None, *, max_articles=None):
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
            seen.add(article)
            rows.append(
                {
                    "article": article,
                    "product_name": good.get("vendorCode") or "",
                    "price": price,
                    "discount": discount,
                    "discounted_price": discounted_price,
                    "status": "WB Prices API",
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
):
    article_ids = known_articles(user, token, payload, max_articles=max_articles)
    names = product_names(user, token)
    dom_rows = [] if dom_rows_override is _DOM_ROWS_UNSET else list(dom_rows_override or [])
    dom_error = dom_error_override

    if dom_rows_override is _DOM_ROWS_UNSET:
        try:
            dom_rows = fetch_dom_price_rows(user, token)
        except WBDOMParserError as exc:
            dom_error = exc
            logger.warning("WB DOM failed for token %s, using Prices API fallback: %s", token.id, exc)

    dom_map = {str(row.get("article")): row for row in dom_rows}
    missing_articles = [article for article in article_ids if str(article) not in dom_map]
    api_rows = []
    if missing_articles or not dom_rows:
        try:
            api_rows = fetch_wb_prices_api_rows(
                token,
                missing_articles or article_ids,
                max_articles=max_articles,
            )
        except WBAPIError as exc:
            if not dom_rows:
                raise
            logger.warning("WB Prices API fallback failed for token %s; returning DOM rows", token.id)

    row_map = {str(row.get("article")): row for row in dom_rows}
    row_map.update({str(row.get("article")): row for row in api_rows})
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
        source = "wb_dom+prices_api_fallback"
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


def hourly_reprice_active_tokens(token_ids=None):
    from api_tokens.models import UserWBToken

    max_tokens = _int_env("WB_REPRICER_MAX_TOKENS", 0)
    max_articles = _int_env("WB_REPRICER_MAX_ARTICLES", 120)

    tokens = UserWBToken.objects.get_active_tokens().select_related("user").order_by("id")
    if token_ids is not None:
        tokens = tokens.filter(id__in=list(token_ids))
    if max_tokens > 0:
        tokens = tokens[:max_tokens]

    tokens = list(tokens)
    token_sellers = {}
    seller_ids = []
    for token in tokens:
        if is_demo_token(token):
            continue
        seller_id = resolve_cabinet_dom_seller_id(token)
        token_sellers[token.id] = seller_id
        if seller_id and seller_id not in seller_ids:
            seller_ids.append(seller_id)

    batch_by_seller = {}
    if seller_ids:
        try:
            batch = parse_wb_dom_prices_batch(seller_ids)
            batch_by_seller = {item["seller_id"]: item for item in batch.get("results", [])}
        except Exception as exc:
            logger.exception("WB DOM cabinet batch failed; using Prices API fallback")
            batch_by_seller = {
                seller_id: {"status": "error", "error": str(exc), "rows": {}}
                for seller_id in seller_ids
            }

    results = []
    deferred_token_ids = []
    for token in tokens:
        if is_demo_token(token):
            results.append({"token_id": token.id, "skipped": "demo"})
            continue

        try:
            seller_id = token_sellers.get(token.id, "")
            batch_entry = batch_by_seller.get(seller_id, {})
            raw_dom_rows = batch_entry.get("rows") or {}
            dom_rows = serialize_dom_price_rows(token.user, token, raw_dom_rows)
            dom_error = None
            if not seller_id:
                dom_error = WBDOMParserError("cabinet_seller_not_found")
            elif batch_entry.get("status") in {"deferred", "error"}:
                dom_error = WBDOMParserError(batch_entry.get("error") or batch_entry.get("state") or "wb_dom_failed")
            if batch_entry.get("status") == "deferred":
                deferred_token_ids.append(token.id)

            rows, source, api_error = fetch_price_rows(
                token.user,
                token,
                max_articles=max_articles,
                dom_rows_override=dom_rows,
                dom_error_override=dom_error,
            )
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
        if value in ("", None):
            return Decimal(str(default))
        return Decimal(str(value))
    except Exception:
        return Decimal(str(default))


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
    if missing:
        RepricerArticleRule.objects.bulk_create(missing, ignore_conflicts=True)

    rule.article_rules.exclude(article_id__in=article_ids).delete()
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
        "min_price": float(article_rule.min_price),
        "max_price": float(article_rule.max_price),
        "target_margin": float(article_rule.target_margin),
        "price_step": float(article_rule.price_step),
        "max_change_percent": float(article_rule.max_change_percent),
        "keep_discount": article_rule.keep_discount,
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
        "updated_at": rule.updated_at,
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
        "error": log.error,
        "created_at": log.created_at,
    }


def get_or_create_repricer_rule(user, token):
    rule, _ = RepricerRule.objects.get_or_create(user=token.user, token=token, name="Репрайсер WB")
    sync_repricer_article_rules(rule)
    return rule


def boolean_value(value, default=False):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def update_repricer_rule(rule, data):
    rule.name = data.get("name") or rule.name
    rule.is_enabled = boolean_value(data.get("is_enabled"), rule.is_enabled)
    rule.save(update_fields=["name", "is_enabled", "updated_at"])

    article_rules = {item.article_id: item for item in sync_repricer_article_rules(rule)}
    requested_articles = data.get("articles") or []
    if not isinstance(requested_articles, list):
        requested_articles = []

    enabled_ids = {
        str(item.get("article_id") or "").strip()
        for item in requested_articles
        if isinstance(item, dict) and boolean_value(item.get("is_enabled"), False)
    }
    enabled_limit = plan_limit(rule.user, "repricer_skus", default=0)
    if enabled_limit is not None and len(enabled_ids) > enabled_limit:
        raise ValidationError(f"Тариф разрешает включить репрайсер максимум для {enabled_limit} товаров")

    valid_strategies = {choice[0] for choice in RepricerArticleRule.STRATEGY_CHOICES}
    for item in requested_articles:
        if not isinstance(item, dict):
            continue
        article_id = str(item.get("article_id") or "").strip()
        article_rule = article_rules.get(article_id)
        if not article_rule:
            continue

        article_rule.is_enabled = boolean_value(item.get("is_enabled"), article_rule.is_enabled)
        strategy = item.get("strategy") or article_rule.strategy
        if strategy in valid_strategies:
            article_rule.strategy = strategy
        article_rule.min_price = max(Decimal("0"), decimal_number(item.get("min_price"), article_rule.min_price))
        article_rule.max_price = max(Decimal("0"), decimal_number(item.get("max_price"), article_rule.max_price))
        if article_rule.max_price and article_rule.min_price and article_rule.max_price < article_rule.min_price:
            article_rule.max_price = article_rule.min_price
        article_rule.target_margin = max(
            Decimal("0"),
            min(Decimal("95"), decimal_number(item.get("target_margin"), article_rule.target_margin)),
        )
        article_rule.price_step = max(Decimal("0.01"), decimal_number(item.get("price_step"), article_rule.price_step))
        article_rule.max_change_percent = max(
            Decimal("0.01"),
            min(Decimal("80"), decimal_number(item.get("max_change_percent"), article_rule.max_change_percent)),
        )
        article_rule.keep_discount = boolean_value(item.get("keep_discount"), article_rule.keep_discount)
        article_rule.save(
            update_fields=[
                "is_enabled",
                "strategy",
                "min_price",
                "max_price",
                "target_margin",
                "price_step",
                "max_change_percent",
                "keep_discount",
                "updated_at",
            ]
        )
    return rule


def latest_repricer_logs(user, limit=30):
    return [
        serialize_repricer_log(log)
        for log in RepricerLog.objects.filter(token__in=get_accessible_wb_tokens(user)).select_related("token", "rule").order_by("-created_at")[:limit]
    ]


def cost_map_for_articles(user, article_ids):
    costs = ProductCost.objects.filter(user=user, article_number__in=article_ids)
    result = {}
    for cost in costs:
        result[str(cost.article_number)] = cost.cost_price + cost.packaging_cost + cost.other_cost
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
    old_price = decimal_number(row.get("discounted_price") or row.get("price"))
    old_base_price = decimal_number(row.get("price") or old_price)
    discount = decimal_number(row.get("discount"))
    cost = decimal_number(costs.get(article))
    decision = "hold"

    if old_price <= 0:
        return {
            "article_id": article,
            "old_price": old_price,
            "new_price": old_price,
            "old_base_price": old_base_price,
            "new_base_price": old_base_price,
            "discount": discount,
            "decision": "skip: current price not found",
            "metrics": {"cost": float(cost)},
            "status": "skipped",
        }

    target_price = old_price
    if rule.strategy == "corridor":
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
        if cost > 0:
            margin_part = Decimal("1") - (rule.target_margin / Decimal("100"))
            target_price = cost / margin_part if margin_part > 0 else old_price
            decision = "align to target margin"
        elif rule.min_price and old_price < rule.min_price:
            target_price = rule.min_price
            decision = "increase to min: cost missing"

    target_price = clamp_price(target_price, rule)
    target_price = limit_price_change(old_price, target_price, rule.max_change_percent)
    target_price = clamp_price(target_price, rule)

    if abs(target_price - old_price) < Decimal("0.01"):
        target_price = old_price
        decision = "hold: inside limits"

    if rule.keep_discount and discount > 0 and discount < 95:
        new_base_price = target_price / (Decimal("1") - discount / Decimal("100"))
    else:
        new_base_price = target_price
        discount = Decimal("0")

    target_price = target_price.quantize(Decimal("0.01"))
    new_base_price = new_base_price.quantize(Decimal("0.01"))
    return {
        "article_id": article,
        "old_price": old_price.quantize(Decimal("0.01")),
        "new_price": target_price.quantize(Decimal("0.01")),
        "old_base_price": old_base_price.quantize(Decimal("0.01")),
        "new_base_price": new_base_price,
        "discount": discount.quantize(Decimal("0.01")),
        "decision": decision,
        "metrics": {
            "cost": float(cost),
            "margin_percent": float(((target_price - cost) / target_price * 100) if target_price and cost else 0),
            "source": row.get("status") or "WB DOM",
        },
        "status": "preview",
    }


def build_price_upload_payload(decisions):
    data = []
    for item in decisions:
        article = str(item["article_id"])
        if not article.isdigit() or item.get("status") == "skipped":
            continue
        if decimal_number(item["new_base_price"]) <= 0:
            continue
        data.append(
            {
                "nmID": int(article),
                "price": int(decimal_number(item["new_base_price"])),
                "discount": int(decimal_number(item["discount"])),
            }
        )
    return {"data": data}


def upload_reprice_task(rule, decisions):
    payload = build_price_upload_payload(decisions)
    if not payload["data"]:
        return {"skipped": "no valid prices"}
    return wb_request("POST", UPLOAD_PRICES_URL, rule.token.wb_api_token, json=payload, timeout=40, expected=(200,))


def run_repricer_rule(rule, *, dry_run=True, prepared=None, use_cached_prices=False):
    article_rules = [item for item in sync_repricer_article_rules(rule) if item.is_enabled]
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
            rows, price_source, price_source_error = fetch_price_rows(
                rule.user,
                rule.token,
                {"article_ids": article_ids},
            )
        row_map = {str(row.get("article")): row for row in rows}
        costs = cost_map_for_articles(rule.user, article_ids)
        decisions = []
        for article_rule in article_rules:
            article = article_rule.article_id
            row = row_map.get(article) or {"article": article, "status": "not_found"}
            decisions.append(decide_reprice(row, article_rule, costs))

    status = "preview" if dry_run else "sent"
    external_error = ""
    if not dry_run and rule.is_enabled and not is_demo_token(rule.token):
        try:
            upload_reprice_task(rule, decisions)
        except WBAPIError as exc:
            status = "error"
            external_error = str(exc)
    elif not dry_run and not rule.is_enabled:
        status = "skipped"
        external_error = "Rule is disabled"

    for item in decisions:
        item_status = item.get("status") if item.get("status") == "skipped" else status
        RepricerLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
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
    rule.save(update_fields=["last_run_at", "updated_at"])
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
            entity_changes = [
                {
                    "entity_id": item.get("article_id"),
                    "percent": abs(item["new_price"] - item["old_price"]) / item["old_price"] * 100,
                }
                for item in preview.get("decisions", [])
                if item.get("old_price")
            ]
            ensure_automation_allowed(
                policy,
                dry_run=False,
                change_percent=max((item["percent"] for item in entity_changes), default=0),
                entity_changes=entity_changes,
                target_values=[item.get("new_price") for item in preview.get("decisions", [])],
            )
            result = run_repricer_rule(rule, dry_run=False, prepared=preview)
            applied = result.get("status") == "sent"
            for item in result.get("decisions", []):
                record_automation_run(
                    policy,
                    actor=rule.user,
                    entity_id=item.get("article_id"),
                    before={"price": item.get("old_price"), "base_price": item.get("old_base_price"), "discount": item.get("discount")},
                    after={"price": item.get("new_price"), "base_price": item.get("new_base_price"), "discount": item.get("discount")},
                    reason=item.get("decision", "scheduled repricer"),
                    status="applied" if applied else "error",
                    can_rollback=applied,
                )
            results.append({"rule_id": rule.id, "status": result.get("status"), "decisions": len(result.get("decisions", []))})
        except AutomationBlocked as exc:
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except Exception as exc:
            logger.exception("Repricer rule %s failed", rule.id)
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
