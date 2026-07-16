import logging
import os
import uuid
from decimal import Decimal, ROUND_HALF_UP

from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from common.wb_api import WBAPIError, is_demo_token, number, resolve_wb_seller_id, wb_request
from common.wb_dom_parser import WBDOMParserError, parse_wb_dom_prices
from statistics_app.models import Statics
from unit_economics.models import ProductCost

from .models import RepricerLog, RepricerRule


logger = logging.getLogger("price_tools")

GOODS_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"
UPLOAD_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/upload/task"
PRICE_CACHE_TIMEOUT = int(os.getenv("WB_REPRICER_CACHE_TTL", "3600"))
REPRICER_LOCK_KEY = "price_tools:hourly_repricer:lock"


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
    payload = payload or {}
    articles = split_articles(payload.get("articles") or payload.get("article_ids"))
    if not articles:
        articles = split_articles(token.articul_numbers or [])
    if not articles:
        rows = (
            Statics.objects.filter(user=user, token=token)
            .order_by("article_number_WB")
            .values_list("article_number_WB", flat=True)
            .distinct()
        )
        articles = split_articles(list(rows))

    if max_articles:
        return articles[: int(max_articles)]
    return articles


def product_names(user, token):
    rows = (
        Statics.objects.filter(user=user, token=token)
        .exclude(product_name="")
        .order_by("-date")
        .values("article_number_WB", "product_name")
    )
    names = {}
    for row in rows:
        article = str(row["article_number_WB"])
        names.setdefault(article, row.get("product_name") or "")
    return names


def fetch_dom_price_rows(user, token, payload=None, *, max_articles=None):
    article_ids = known_articles(user, token, payload, max_articles=max_articles)
    seller_id = resolve_wb_seller_id(token)
    if seller_id and not token.seller_id:
        token.seller_id = seller_id
        token.save(update_fields=["seller_id", "updated_at"])
    if not seller_id and not article_ids:
        return []

    parsed_rows = parse_wb_dom_prices(seller_id=seller_id, article_ids=article_ids)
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


def fetch_wb_prices_api_rows(token, article_ids=None, *, max_articles=None):
    requested = set(split_articles(article_ids))
    rows = []
    seen = set()
    page_limit = 1000

    for page in range(1000):
        response = wb_request(
            "GET",
            GOODS_PRICES_URL,
            token.wb_api_token,
            params={"limit": page_limit, "offset": page * page_limit},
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
        if len(goods) < page_limit:
            break
    else:
        raise WBAPIError("Превышен безопасный лимит страниц WB Prices API.")

    if max_articles:
        return rows[: int(max_articles)]
    return rows


def fetch_price_rows(user, token, payload=None, *, max_articles=None):
    article_ids = known_articles(user, token, payload, max_articles=max_articles)
    names = product_names(user, token)
    dom_rows = []
    dom_error = None

    try:
        dom_rows = fetch_dom_price_rows(
            user,
            token,
            {"article_ids": article_ids},
            max_articles=max_articles,
        )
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


def hourly_reprice_active_tokens():
    from api_tokens.models import UserWBToken

    max_tokens = _int_env("WB_REPRICER_MAX_TOKENS", 0)
    max_articles = _int_env("WB_REPRICER_MAX_ARTICLES", 120)

    tokens = UserWBToken.objects.get_active_tokens().select_related("user").order_by("id")
    if max_tokens > 0:
        tokens = tokens[:max_tokens]

    results = []
    for token in tokens:
        if is_demo_token(token):
            results.append({"token_id": token.id, "skipped": "demo"})
            continue

        try:
            rows, source, api_error = fetch_price_rows(token.user, token, max_articles=max_articles)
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
        "results": results,
    }


def decimal_number(value, default="0"):
    try:
        if value in ("", None):
            return Decimal(str(default))
        return Decimal(str(value))
    except Exception:
        return Decimal(str(default))


def serialize_repricer_rule(rule):
    return {
        "id": rule.id,
        "token_id": rule.token_id,
        "token_name": rule.token.token_name,
        "name": rule.name,
        "is_enabled": rule.is_enabled,
        "strategy": rule.strategy,
        "article_ids": rule.article_ids or [],
        "min_price": float(rule.min_price),
        "max_price": float(rule.max_price),
        "target_margin": float(rule.target_margin),
        "price_step": float(rule.price_step),
        "max_change_percent": float(rule.max_change_percent),
        "rounding": rule.rounding,
        "keep_discount": rule.keep_discount,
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
    rule, _ = RepricerRule.objects.get_or_create(user=user, token=token, name="Репрайсер WB")
    return rule


def update_repricer_rule(rule, data):
    rule.name = data.get("name") or rule.name
    rule.is_enabled = bool(data.get("is_enabled"))
    rule.strategy = data.get("strategy") or rule.strategy
    rule.article_ids = split_articles(data.get("article_ids") or data.get("articles"))
    rule.min_price = decimal_number(data.get("min_price"), rule.min_price)
    rule.max_price = decimal_number(data.get("max_price"), rule.max_price)
    if rule.max_price and rule.min_price and rule.max_price < rule.min_price:
        rule.max_price = rule.min_price
    rule.target_margin = max(Decimal("0"), min(Decimal("95"), decimal_number(data.get("target_margin"), rule.target_margin)))
    rule.price_step = max(Decimal("1"), decimal_number(data.get("price_step"), rule.price_step))
    rule.max_change_percent = max(Decimal("1"), min(Decimal("80"), decimal_number(data.get("max_change_percent"), rule.max_change_percent)))
    rule.rounding = data.get("rounding") or rule.rounding
    rule.keep_discount = bool(data.get("keep_discount", True))
    rule.save()
    return rule


def latest_repricer_logs(user, limit=30):
    return [
        serialize_repricer_log(log)
        for log in RepricerLog.objects.filter(user=user).select_related("token", "rule").order_by("-created_at")[:limit]
    ]


def cost_map_for_articles(user, article_ids):
    costs = ProductCost.objects.filter(user=user, article_number__in=article_ids)
    result = {}
    for cost in costs:
        result[str(cost.article_number)] = cost.cost_price + cost.packaging_cost + cost.other_cost
    return result


def apply_rounding(value, mode):
    if mode == "none":
        return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    rounded = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if mode == "9":
        return max(Decimal("9"), (rounded // Decimal("10")) * Decimal("10") + Decimal("9"))
    if mode == "90":
        return max(Decimal("90"), (rounded // Decimal("100")) * Decimal("100") + Decimal("90"))
    if mode == "99":
        return max(Decimal("99"), (rounded // Decimal("100")) * Decimal("100") + Decimal("99"))
    return rounded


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
    target_price = apply_rounding(target_price, rule.rounding)
    target_price = clamp_price(target_price, rule)

    if abs(target_price - old_price) < Decimal("1"):
        target_price = old_price
        decision = "hold: inside limits"

    if rule.keep_discount and discount > 0 and discount < 95:
        new_base_price = target_price / (Decimal("1") - discount / Decimal("100"))
    else:
        new_base_price = target_price
        discount = Decimal("0")

    new_base_price = new_base_price.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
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


def run_repricer_rule(rule, *, dry_run=True):
    article_ids = rule.article_ids or known_articles(rule.user, rule.token, {})
    article_ids = split_articles(article_ids)
    if not article_ids:
        return {"decisions": [], "status": "skipped", "external_error": "No articles configured"}

    rows, price_source, price_source_error = fetch_price_rows(
        rule.user,
        rule.token,
        {"article_ids": article_ids},
    )
    row_map = {str(row.get("article")): row for row in rows}
    costs = cost_map_for_articles(rule.user, article_ids)
    decisions = []
    for article in article_ids:
        row = row_map.get(str(article)) or {"article": str(article), "status": "not_found"}
        decisions.append(decide_reprice(row, rule, costs))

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


def process_enabled_repricer_rules():
    results = []
    rules = RepricerRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            result = run_repricer_rule(rule, dry_run=False)
            results.append({"rule_id": rule.id, "status": result.get("status"), "decisions": len(result.get("decisions", []))})
        except Exception as exc:
            logger.exception("Repricer rule %s failed", rule.id)
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
