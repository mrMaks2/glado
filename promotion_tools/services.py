import hashlib
import json
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db.models import Sum
from django.utils import timezone

from accounts.entitlements import plan_limit
from common.wb_api import WBAPIError, get_accessible_wb_tokens, is_demo_token, number, wb_request
from statistics_app.models import Statics
from unit_economics.execution_locks import locked_write

from .models import AutoBidderLog, AutoBidderRule


BIDS_UPDATE_URL = "https://advert-api.wildberries.ru/api/advert/v1/bids"
CAMPAIGNS_URL = "https://advert-api.wildberries.ru/api/advert/v3/adverts"
CAMPAIGN_COUNT_URL = "https://advert-api.wildberries.ru/adv/v1/promotion/count"
CAMPAIGN_STATS_URL = "https://advert-api.wildberries.ru/adv/v3/fullstats"
BIDS_MIN_URL = "https://advert-api.wildberries.ru/api/advert/v1/bids/min"
BIDS_RECOMMENDATIONS_URL = "https://advert-api.wildberries.ru/api/advert/v0/bids/recommendations"
CAMPAIGN_PAUSE_URL = "https://advert-api.wildberries.ru/adv/v0/pause"
CAMPAIGN_START_URL = "https://advert-api.wildberries.ru/adv/v0/start"
MONEY_STEP = Decimal("0.01")


class AutobidderSafetyError(RuntimeError):
    def __init__(self, message, *, code="autobidder_safety_blocked"):
        super().__init__(message)
        self.code = code


def normalize_ids(value):
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    elif value:
        raw_items = str(value).replace(";", ",").split(",")
    else:
        raw_items = []

    result = []
    seen = set()
    for item in raw_items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def chunked(values, size=50):
    values = list(values or [])
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _decimal(value, field_name, *, default=None):
    if value in (None, ""):
        if default is not None:
            return Decimal(str(default))
        raise ValueError(f"Заполните поле «{field_name}»")
    try:
        result = Decimal(str(value)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Поле «{field_name}» должно быть числом") from exc
    if not result.is_finite():
        raise ValueError(f"Поле «{field_name}» должно быть конечным числом")
    return result


def _boolean(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _validate_numeric_ids(values, field_name):
    invalid = [item for item in values if not str(item).isdigit()]
    if invalid:
        raise ValueError(f"В поле «{field_name}» допустимы только числовые ID: {', '.join(invalid)}")


def serialize_autobidder_rule(rule):
    budget_threshold = (rule.daily_budget * rule.budget_stop_percent / 100).quantize(MONEY_STEP)
    return {
        "id": rule.id,
        "token_id": rule.token_id,
        "token_name": rule.token.token_name,
        "name": rule.name,
        "is_enabled": rule.is_enabled,
        "strategy": rule.strategy,
        "campaign_ids": rule.campaign_ids or [],
        "article_ids": rule.article_ids or [],
        "target_cpo": float(rule.target_cpo),
        "target_cpc": float(rule.target_cpc),
        "placement": rule.placement,
        "min_bid": float(rule.min_bid),
        "max_bid": float(rule.max_bid),
        "bid_step": float(rule.bid_step),
        "daily_budget": float(rule.daily_budget),
        "budget_stop_percent": float(rule.budget_stop_percent),
        "budget_threshold": float(budget_threshold),
        "auto_resume_after_budget": rule.auto_resume_after_budget,
        "use_wb_recommendations": rule.use_wb_recommendations,
        "attribution_days": rule.attribution_days,
        "cooldown_minutes": rule.cooldown_minutes,
        "min_views": rule.min_views,
        "min_clicks": rule.min_clicks,
        "min_spend": float(rule.min_spend),
        "budget_paused_campaign_ids": rule.budget_paused_campaign_ids or [],
        "budget_paused_on": rule.budget_paused_on,
        "last_budget_spend": float(rule.last_budget_spend),
        "last_budget_checked_at": rule.last_budget_checked_at,
        "last_run_at": rule.last_run_at,
        "last_applied_at": rule.last_applied_at,
        "last_snapshot_key": rule.last_snapshot_key,
        "updated_at": rule.updated_at,
    }


def get_or_create_autobidder_rule(user, token):
    rule, _ = AutoBidderRule.objects.get_or_create(user=token.user, token=token, name="Автобиддер WB")
    return rule


def validate_autobidder_rule(rule, *, require_operational=False):
    campaign_ids = normalize_ids(rule.campaign_ids)
    article_ids = normalize_ids(rule.article_ids)
    _validate_numeric_ids(campaign_ids, "ID кампаний")
    _validate_numeric_ids(article_ids, "Артикулы WB")

    if rule.strategy not in dict(AutoBidderRule.STRATEGY_CHOICES):
        raise ValueError("Выбрана неизвестная стратегия автобиддера")
    if rule.placement not in dict(AutoBidderRule.PLACEMENT_CHOICES):
        raise ValueError("Выбрано неизвестное место размещения")
    if rule.min_bid < MONEY_STEP:
        raise ValueError("Минимальная ставка должна быть не меньше 0,01 ₽")
    if rule.max_bid < rule.min_bid:
        raise ValueError("Максимальная ставка не может быть меньше минимальной")
    if rule.bid_step < MONEY_STEP:
        raise ValueError("Шаг ставки должен быть не меньше 0,01 ₽")
    if rule.daily_budget < 0:
        raise ValueError("Дневной бюджет не может быть отрицательным")
    if not Decimal("50") <= rule.budget_stop_percent <= Decimal("100"):
        raise ValueError("Порог остановки должен быть от 50 до 100%")
    if not 1 <= int(rule.attribution_days) <= 31:
        raise ValueError("Период атрибуции должен быть от 1 до 31 дня")
    if not 15 <= int(rule.cooldown_minutes) <= 10080:
        raise ValueError("Пауза между изменениями должна быть от 15 минут до 7 дней")
    if rule.strategy == "target_cpo" and rule.target_cpo <= 0:
        raise ValueError("Для стратегии CPO задайте положительный целевой CPO")
    if rule.strategy == "target_cpc" and rule.target_cpc <= 0:
        raise ValueError("Для стратегии CPC задайте положительный целевой CPC")

    if require_operational or rule.is_enabled:
        if not campaign_ids:
            raise ValueError("Добавьте хотя бы одну рекламную кампанию")
        if not article_ids:
            raise ValueError("Выберите хотя бы один артикул WB")
        if rule.daily_budget <= 0:
            raise ValueError("Для активного автобиддера задайте дневной бюджет больше 0 ₽")


def update_autobidder_rule(rule, data, *, persist=True):
    rule.name = str(data.get("name") or rule.name).strip()[:120]
    rule.is_enabled = _boolean(data.get("is_enabled"), rule.is_enabled)
    rule.strategy = data.get("strategy") or rule.strategy
    rule.placement = data.get("placement") or rule.placement

    campaign_ids = normalize_ids(data.get("campaign_ids", rule.campaign_ids))
    article_ids = normalize_ids(data.get("article_ids", rule.article_ids))
    campaign_limit = plan_limit(rule.user, "autobidder_campaigns", default=0, token=rule.token)
    if campaign_limit is not None and len(campaign_ids) > campaign_limit:
        raise ValueError(f"Тариф разрешает управлять максимум {campaign_limit} рекламными кампаниями")
    rule.campaign_ids = campaign_ids
    rule.article_ids = article_ids
    rule.target_cpo = _decimal(data.get("target_cpo"), "Целевой CPO", default=rule.target_cpo)
    rule.target_cpc = _decimal(data.get("target_cpc"), "Целевой CPC", default=rule.target_cpc)
    rule.min_bid = _decimal(data.get("min_bid"), "Минимальная ставка", default=rule.min_bid)
    rule.max_bid = _decimal(data.get("max_bid"), "Максимальная ставка", default=rule.max_bid)
    rule.bid_step = _decimal(data.get("bid_step"), "Шаг ставки", default=rule.bid_step)
    rule.daily_budget = _decimal(data.get("daily_budget"), "Дневной бюджет", default=rule.daily_budget)
    rule.budget_stop_percent = _decimal(
        data.get("budget_stop_percent"),
        "Порог остановки",
        default=rule.budget_stop_percent,
    )
    rule.auto_resume_after_budget = _boolean(
        data.get("auto_resume_after_budget"),
        rule.auto_resume_after_budget,
    )
    rule.use_wb_recommendations = _boolean(
        data.get("use_wb_recommendations"), rule.use_wb_recommendations
    )
    rule.attribution_days = max(1, min(31, int(data.get("attribution_days") or rule.attribution_days)))
    rule.cooldown_minutes = max(15, min(10080, int(data.get("cooldown_minutes") or rule.cooldown_minutes)))
    rule.min_views = max(0, int(data.get("min_views") if data.get("min_views") not in (None, "") else rule.min_views))
    rule.min_clicks = max(0, int(data.get("min_clicks") if data.get("min_clicks") not in (None, "") else rule.min_clicks))
    rule.min_spend = max(Decimal("0"), _decimal(data.get("min_spend"), "Минимальный расход", default=rule.min_spend))
    validate_autobidder_rule(rule)
    rule.full_clean(validate_unique=False)
    if persist:
        rule.save()
    else:
        rule._preview_only = True
    return rule


def collect_article_metrics(rule, days=7):
    date_to = timezone.localdate() - timedelta(days=1)
    date_from = date_to - timedelta(days=max(1, int(days)) - 1)
    queryset = Statics.objects.filter(token=rule.token, date__range=(date_from, date_to))
    article_ids = normalize_ids(rule.article_ids)
    if article_ids:
        queryset = queryset.filter(article_number_WB__in=article_ids)

    rows = (
        queryset.values("article_number_WB", "product_name")
        .annotate(
            views=Sum("views_PK"),
            clicks=Sum("clicks_PK"),
            orders=Sum("orders_num_PK"),
            order_sum=Sum("orders_sum_PK"),
            cost=Sum("adv_expenses"),
        )
        .order_by("article_number_WB")
    )
    return date_from, date_to, list(rows)


def _campaign_ids_from_count(payload):
    result = []
    seen = set()
    groups = payload.get("adverts") if isinstance(payload, dict) else []
    for group in groups or []:
        for item in group.get("advert_list") or group.get("advertList") or []:
            campaign_id = str(item.get("advertId") or item.get("advert_id") or item.get("id") or "")
            if campaign_id.isdigit() and campaign_id not in seen:
                seen.add(campaign_id)
                result.append(campaign_id)
    return result


def fetch_available_campaigns(token):
    """Return campaign cards for a searchable user-facing selector."""

    if is_demo_token(token):
        return []
    payload = wb_request(
        "GET",
        CAMPAIGN_COUNT_URL,
        token.wb_api_token,
        timeout=40,
        expected=(200,),
        cache_ttl=60,
    )
    campaign_ids = _campaign_ids_from_count(payload)
    campaigns = []
    for campaign_batch in chunked(campaign_ids, 50):
        details = wb_request(
            "GET",
            CAMPAIGNS_URL,
            token.wb_api_token,
            params={"ids": ",".join(campaign_batch)},
            timeout=40,
            expected=(200,),
            cache_ttl=60,
        )
        adverts = details.get("adverts") if isinstance(details, dict) else []
        for advert in adverts or []:
            settings = advert.get("settings") or {}
            nm_settings = advert.get("nm_settings") or []
            campaigns.append(
                {
                    "id": str(advert.get("id") or ""),
                    "name": settings.get("name") or f"Кампания {advert.get('id')}",
                    "status": advert.get("status"),
                    "bid_type": advert.get("bid_type"),
                    "payment_type": settings.get("payment_type") or "cpm",
                    "placements": settings.get("placements") or {},
                    "article_ids": [
                        str(item.get("nm_id")) for item in nm_settings if item.get("nm_id") is not None
                    ],
                }
            )
    return sorted(campaigns, key=lambda item: (item.get("status") != 9, item.get("name") or "", item["id"]))


def _iter_nm_metric_rows(value):
    if isinstance(value, list):
        for item in value:
            yield from _iter_nm_metric_rows(item)
        return
    if not isinstance(value, dict):
        return
    article = value.get("nmId") or value.get("nm_id") or value.get("nmID")
    metric_keys = {"views", "clicks", "orders", "sum", "atbs", "shks"}
    if article is not None and metric_keys.intersection(value):
        yield value
        return
    for nested in value.values():
        if isinstance(nested, (dict, list)):
            yield from _iter_nm_metric_rows(nested)


def _add_campaign_metric(bucket, row):
    bucket["views"] += number(row.get("views"))
    bucket["clicks"] += number(row.get("clicks"))
    bucket["orders"] += number(row.get("orders") if row.get("orders") is not None else row.get("shks"))
    bucket["cost"] += number(row.get("sum") if row.get("sum") is not None else row.get("cost"))
    bucket["atbs"] += number(row.get("atbs"))


def fetch_campaign_article_metrics(rule, days=None):
    """Read attribution at campaign × article granularity from WB fullstats."""

    days = max(1, min(31, int(days or rule.attribution_days or 7)))
    date_to = timezone.localdate() - timedelta(days=1)
    date_from = date_to - timedelta(days=days - 1)
    campaign_ids = normalize_ids(rule.campaign_ids)
    article_ids = set(normalize_ids(rule.article_ids))

    if is_demo_token(rule.token):
        _, _, rows = collect_article_metrics(rule, days=days)
        metrics = {}
        for campaign_id in campaign_ids:
            for row in rows:
                article = str(row.get("article_number_WB") or "")
                if article in article_ids:
                    metrics[(campaign_id, article)] = {
                        "views": number(row.get("views")),
                        "clicks": number(row.get("clicks")),
                        "orders": number(row.get("orders")),
                        "cost": number(row.get("cost")),
                        "atbs": 0,
                    }
        snapshot_payload = {
            f"{campaign_id}:{article_id}": values
            for (campaign_id, article_id), values in metrics.items()
        }
    else:
        metrics = {}
        raw_batches = []
        for campaign_batch in chunked(campaign_ids, 50):
            payload = wb_request(
                "GET",
                CAMPAIGN_STATS_URL,
                rule.token.wb_api_token,
                params={
                    "ids": ",".join(campaign_batch),
                    "beginDate": date_from.isoformat(),
                    "endDate": date_to.isoformat(),
                },
                timeout=40,
                expected=(200, 204),
                cache_ttl=60,
            )
            batch_rows = [] if payload is None else payload if isinstance(payload, list) else payload.get("adverts", [])
            if not isinstance(batch_rows, list):
                raise AutobidderSafetyError(
                    "WB вернул неожиданный формат статистики кампаний. Изменение ставок заблокировано.",
                    code="campaign_metrics_invalid",
                )
            raw_batches.append(batch_rows)
            for campaign in batch_rows:
                campaign_id = str(campaign.get("advertId") or campaign.get("advert_id") or "")
                if campaign_id not in campaign_ids:
                    continue
                for row in _iter_nm_metric_rows(campaign.get("days") or campaign):
                    article = str(row.get("nmId") or row.get("nm_id") or row.get("nmID") or "")
                    if article not in article_ids:
                        continue
                    bucket = metrics.setdefault(
                        (campaign_id, article),
                        {"views": 0, "clicks": 0, "orders": 0, "cost": 0, "atbs": 0},
                    )
                    _add_campaign_metric(bucket, row)
        snapshot_payload = raw_batches

    stable = json.dumps(snapshot_payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    snapshot_key = hashlib.sha256(
        f"{date_from}:{date_to}:{stable}".encode("utf-8")
    ).hexdigest()
    return date_from, date_to, metrics, snapshot_key


def fetch_minimum_bids(rule, states, article_ids_by_campaign=None):
    if is_demo_token(rule.token):
        return {}
    result = {}
    placement_type = "recommendation" if rule.placement == "recommendations" else rule.placement
    for campaign_id in normalize_ids(rule.campaign_ids):
        requested_articles = (
            list((article_ids_by_campaign or {}).get(campaign_id) or [])
            if article_ids_by_campaign is not None
            else normalize_ids(rule.article_ids)
        )
        if not requested_articles:
            continue
        state = states.get(campaign_id) or {}
        payment_type = state.get("payment_type") or "cpm"
        payload = wb_request(
            "POST",
            BIDS_MIN_URL,
            rule.token.wb_api_token,
            json={
                "advert_id": int(campaign_id),
                "nm_ids": [int(value) for value in requested_articles[:100]],
                "payment_type": payment_type,
                "placement_types": [placement_type],
            },
            timeout=40,
            expected=(200,),
            cache_ttl=300,
        )
        for item in (payload.get("bids") if isinstance(payload, dict) else []) or []:
            article = str(item.get("nm_id") or "")
            for bid in item.get("bids") or []:
                if bid.get("type") == placement_type:
                    result[(campaign_id, article)] = (
                        Decimal(str(bid.get("value") or 0)) / Decimal("100")
                    ).quantize(MONEY_STEP)
    return result


def fetch_bid_recommendation(rule, campaign_id, article_id, state):
    if is_demo_token(rule.token) or not rule.use_wb_recommendations:
        return {}
    if (state or {}).get("payment_type") != "cpm":
        return {}
    payload = wb_request(
        "GET",
        BIDS_RECOMMENDATIONS_URL,
        rule.token.wb_api_token,
        params={"advertId": int(campaign_id), "nmId": int(article_id)},
        timeout=40,
        expected=(200,),
        cache_ttl=15 * 60,
    )
    base = payload.get("base") if isinstance(payload, dict) else {}
    result = {}
    for key in ("competitiveBid", "leadersBid", "top2"):
        kopecks = ((base or {}).get(key) or {}).get("bidKopecks")
        if kopecks not in (None, 0):
            result[key] = float((Decimal(str(kopecks)) / Decimal("100")).quantize(MONEY_STEP))
    return result


def clamp_bid(value, rule):
    value = Decimal(str(value))
    return max(rule.min_bid, min(rule.max_bid, value)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)


def calculate_bid(row, rule, *, current_bid, official_min_bid=None, recommendation=None):
    clicks = number(row.get("clicks"))
    orders = number(row.get("orders"))
    cost = number(row.get("cost"))
    views = number(row.get("views"))
    ctr = clicks / views * 100 if views else 0
    cpc = cost / clicks if clicks else None
    cpo = cost / orders if orders else None
    old_bid = Decimal(str(current_bid)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
    new_bid = old_bid
    decision = "hold"

    metrics = {
        "views": views,
        "clicks": clicks,
        "orders": orders,
        "cost": cost,
        "ctr": round(ctr, 2),
        "cpc": round(cpc, 2) if cpc is not None else None,
        "cpo": round(cpo, 2) if cpo is not None else None,
        "bid_source": "wb_campaign_sku",
        "official_min_bid": float(official_min_bid) if official_min_bid is not None else None,
        "recommendation": recommendation or {},
    }
    if official_min_bid is not None and (
        Decimal(str(official_min_bid)) > rule.max_bid
        or Decimal(str(official_min_bid)) <= 0
    ):
        return {
            "old_bid": old_bid, "new_bid": old_bid, "actionable": False,
            "placement": rule.placement, "metrics": metrics,
            "decision": "blocked: минимум WB несовместим с разрешённым диапазоном ставки",
        }
    if views <= 0 or views < rule.min_views:
        return {
            "old_bid": old_bid,
            "new_bid": old_bid,
            "decision": f"hold: недостаточно показов ({int(views)} из {rule.min_views})",
            "actionable": False,
            "placement": rule.placement,
            "metrics": metrics,
        }
    if clicks < rule.min_clicks and cost < number(rule.min_spend):
        return {
            "old_bid": old_bid,
            "new_bid": old_bid,
            "decision": (
                f"hold: недостаточно кликов/расхода ({int(clicks)} кликов, "
                f"{round(cost, 2)} ₽)"
            ),
            "actionable": False,
            "placement": rule.placement,
            "metrics": metrics,
        }

    if rule.strategy == "target_cpo":
        target = number(rule.target_cpo)
        if orders and cpo <= target * 0.85:
            new_bid += rule.bid_step
            decision = "increase: CPO ниже цели"
        elif cost and (not orders or cpo > target):
            new_bid -= rule.bid_step
            decision = "decrease: CPO выше цели"
    elif rule.strategy == "target_cpc":
        target = number(rule.target_cpc)
        if clicks and cpc <= target * 0.85:
            new_bid += rule.bid_step
            decision = "increase: CPC ниже цели"
        elif cost and (not clicks or cpc > target):
            new_bid -= rule.bid_step
            decision = "decrease: CPC выше цели"
    else:
        if ctr >= 1 and orders:
            new_bid += rule.bid_step
            decision = "increase: есть спрос и заказы"
        elif views and ctr < 0.4:
            new_bid -= rule.bid_step
            decision = "decrease: слабый CTR"

    new_bid = clamp_bid(new_bid, rule)
    if official_min_bid is not None:
        new_bid = max(new_bid, Decimal(str(official_min_bid))).quantize(MONEY_STEP)
    actionable = new_bid != old_bid
    if not actionable and decision == "hold":
        decision = "hold: метрики внутри целевого диапазона"
    return {
        "old_bid": old_bid,
        "new_bid": new_bid,
        "decision": decision,
        "actionable": actionable,
        "placement": rule.placement,
        "metrics": metrics,
    }


def _demo_campaign_states(rule):
    states = {}
    paused_ids = set(normalize_ids(rule.budget_paused_campaign_ids))
    for campaign_id in normalize_ids(rule.campaign_ids):
        bids = {}
        for article_id in normalize_ids(rule.article_ids):
            previous = (
                AutoBidderLog.objects.filter(
                    rule=rule,
                    campaign_id=campaign_id,
                    article_id=article_id,
                    status__in=("applied", "sent"),
                )
                .order_by("-created_at")
                .values_list("new_bid", flat=True)
                .first()
            )
            bids[article_id] = previous if previous is not None else rule.min_bid
        states[campaign_id] = {
            "status": 11 if campaign_id in paused_ids else 9,
            "bids": bids,
            "bid_type": "manual",
            "name": f"Демо-кампания {campaign_id}",
            "payment_type": "cpm",
            "placements": {"search": True, "recommendations": False},
            "article_ids": list(bids),
        }
    return states


def fetch_campaign_states(rule, *, fresh=False):
    if is_demo_token(rule.token):
        return _demo_campaign_states(rule)

    adverts = []
    try:
        for campaign_batch in chunked(normalize_ids(rule.campaign_ids), 50):
            payload = wb_request(
                "GET",
                CAMPAIGNS_URL,
                rule.token.wb_api_token,
                params={"ids": ",".join(campaign_batch)},
                timeout=40,
                expected=(200,),
                cache_ttl=0 if fresh else 2,
                **({"use_cache": False} if fresh else {}),
            )
            batch_adverts = payload.get("adverts") if isinstance(payload, dict) else None
            if not isinstance(batch_adverts, list):
                raise AutobidderSafetyError(
                    "WB вернул неожиданный формат данных кампаний. Изменение ставок заблокировано.",
                    code="campaign_state_invalid",
                )
            adverts.extend(batch_adverts)
    except WBAPIError as exc:
        raise AutobidderSafetyError(
            "Не удалось получить фактические ставки кампаний WB. Изменение ставок заблокировано.",
            code="campaign_state_unavailable",
        ) from exc

    states = {}
    for advert in adverts:
        campaign_id = str(advert.get("id") or "")
        if not campaign_id:
            continue
        bids = {}
        for item in advert.get("nm_settings") or []:
            article_id = str(item.get("nm_id") or "")
            bid_values = item.get("bids_kopecks") or {}
            if rule.placement == "combined":
                bid_kopecks = bid_values.get("combined")
            else:
                bid_kopecks = bid_values.get(rule.placement)
            if bid_kopecks is not None:
                bids[article_id] = (Decimal(str(bid_kopecks)) / 100).quantize(MONEY_STEP)
        states[campaign_id] = {
            "status": advert.get("status"),
            "bids": bids,
            "bid_type": advert.get("bid_type"),
            "name": (advert.get("settings") or {}).get("name") or f"Кампания {campaign_id}",
            "payment_type": (advert.get("settings") or {}).get("payment_type") or "unknown",
            "placements": (advert.get("settings") or {}).get("placements") or {},
            "article_ids": [str(item.get("nm_id")) for item in advert.get("nm_settings") or []],
        }
    return states


def _missing_bid_decision(row, campaign_id, article_id, reason):
    return {
        "article_id": article_id,
        "campaign_id": campaign_id,
        "old_bid": Decimal("0.00"),
        "new_bid": Decimal("0.00"),
        "decision": reason,
        "actionable": False,
        "placement": None,
        "metrics": {
            "views": number(row.get("views")),
            "clicks": number(row.get("clicks")),
            "orders": number(row.get("orders")),
            "cost": number(row.get("cost")),
            "bid_source": "missing",
        },
    }


def prepare_autobidder_run(rule):
    validate_autobidder_rule(rule, require_operational=True)
    budget = check_daily_budget(rule)
    if budget["limit_reached"]:
        return {"decisions": [], "budget": budget, "prepared_at": timezone.now()}

    states = fetch_campaign_states(rule)
    date_from, date_to, metrics, snapshot_key = fetch_campaign_article_metrics(rule)
    cooldown_until = (
        rule.last_applied_at + timedelta(minutes=rule.cooldown_minutes)
        if rule.last_applied_at
        else None
    )
    cooldown_active = bool(cooldown_until and cooldown_until > timezone.now())
    repeated_snapshot = bool(rule.last_snapshot_key and rule.last_snapshot_key == snapshot_key)
    decisions = []
    for campaign_id in normalize_ids(rule.campaign_ids):
        state = states.get(campaign_id)
        for article_id in normalize_ids(rule.article_ids):
            row = metrics.get((campaign_id, article_id))
            if row is None:
                decisions.append(
                    _missing_bid_decision(
                        row or {},
                        campaign_id,
                        article_id,
                        f"blocked: нет статистики кампании по артикулу за {rule.attribution_days} дн.",
                    )
                )
                continue
            if state is None:
                decisions.append(_missing_bid_decision(row, campaign_id, article_id, "blocked: кампания не найдена в WB"))
                continue
            if state.get("payment_type") != "cpm":
                decisions.append(_missing_bid_decision(row, campaign_id, article_id,
                    "blocked: автоматический режим настроен для CPM; CPC или неизвестная единица требуют отдельной настройки"))
                continue
            current_bid = state["bids"].get(article_id)
            if current_bid is None or current_bid <= 0:
                decisions.append(
                    _missing_bid_decision(row, campaign_id, article_id, "blocked: фактическая ставка WB недоступна")
                )
                continue
            decision = {
                "article_id": article_id,
                "campaign_id": campaign_id,
                "campaign_name": state.get("name") or f"Кампания {campaign_id}",
                **calculate_bid(row, rule, current_bid=current_bid),
            }
            decision["metrics"].update(payment_type="cpm", bid_unit="RUB_per_1000_impressions")
            if cooldown_active:
                decision["actionable"] = False
                decision["new_bid"] = decision["old_bid"]
                decision["decision"] = f"hold: пауза после изменения до {timezone.localtime(cooldown_until):%d.%m %H:%M}"
            elif repeated_snapshot:
                decision["actionable"] = False
                decision["new_bid"] = decision["old_bid"]
                decision["decision"] = "hold: на этих данных решение уже применялось"
            decisions.append(decision)

    downward = {}
    for item in decisions:
        if item.get("actionable") is not False and item["new_bid"] < item["old_bid"]:
            downward.setdefault(item["campaign_id"], []).append(item["article_id"])
    minimum_bids = {}
    if downward:
        try:
            minimum_bids = fetch_minimum_bids(rule, states, downward)
        except WBAPIError as exc:
            for item in decisions:
                if item.get("actionable") is not False and item["new_bid"] < item["old_bid"]:
                    item["actionable"] = False
                    item["new_bid"] = item["old_bid"]
                    item["decision"] = "hold: не удалось подтвердить минимальную ставку WB"
                    item["metrics"]["minimum_bid_error"] = str(exc)
    if downward and not is_demo_token(rule.token):
        for item in decisions:
            key = (item.get("campaign_id"), item.get("article_id"))
            if (item.get("actionable") is not False and item["new_bid"] < item["old_bid"]
                    and (key not in minimum_bids or minimum_bids[key] <= 0)):
                item["actionable"] = False
                item["new_bid"] = item["old_bid"]
                item["decision"] = "hold: WB не подтвердил минимум для этой кампании и артикула"
    if minimum_bids:
        for item in decisions:
            minimum = minimum_bids.get((item.get("campaign_id"), item.get("article_id")))
            if minimum is None:
                continue
            item["metrics"]["official_min_bid"] = float(minimum)
            if item.get("actionable") is not False and minimum > rule.max_bid:
                item["actionable"] = False
                item["new_bid"] = item["old_bid"]
                item["decision"] = "blocked: минимум WB выше максимальной ставки продавца"
            elif item.get("actionable") is not False and item["new_bid"] < minimum:
                item["new_bid"] = minimum
                item["decision"] += " · ограничено минимальной ставкой WB"
                item["actionable"] = item["new_bid"] != item["old_bid"]

    recommendation_candidates = [item for item in decisions if item.get("actionable") is not False]
    if rule.use_wb_recommendations and len(recommendation_candidates) <= 5:
        for item in recommendation_candidates:
            state = states.get(item["campaign_id"]) or {}
            try:
                item["metrics"]["recommendation"] = fetch_bid_recommendation(
                    rule, item["campaign_id"], item["article_id"], state
                )
            except WBAPIError as exc:
                item["metrics"]["recommendation_error"] = str(exc)
    elif rule.use_wb_recommendations and recommendation_candidates:
        for item in recommendation_candidates:
            item["metrics"]["recommendation_note"] = (
                "Рекомендации WB не запрошены массово из-за лимита 5 запросов в минуту"
            )
    active_campaign_ids = [campaign_id for campaign_id, state in states.items() if state.get("status") == 9]
    return {
        "decisions": decisions,
        "budget": budget,
        "active_campaign_ids": active_campaign_ids,
        "prepared_at": timezone.now(),
        "date_from": date_from,
        "date_to": date_to,
        "snapshot_key": snapshot_key,
        "cooldown_until": cooldown_until,
        "cooldown_active": cooldown_active,
        "repeated_snapshot": repeated_snapshot,
    }


def build_bid_payload(rule, decisions):
    grouped = {}
    for item in decisions:
        if item.get("actionable") is False:
            continue
        bid = Decimal(str(item["new_bid"]))
        if not bid.is_finite() or not rule.min_bid <= bid <= rule.max_bid:
            raise AutobidderSafetyError(
                "Ставка вне пользовательского диапазона. Обновите предпросмотр.",
                code="bid_outside_seller_limits",
            )
        campaign_id = str(item.get("campaign_id") or "")
        article_id = str(item.get("article_id") or "")
        if not campaign_id.isdigit() or not article_id.isdigit():
            continue
        bid_kopecks = int(
            (Decimal(str(item["new_bid"])) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        if bid_kopecks <= 0:
            continue
        placement = item.get("placement") or rule.placement
        if placement not in dict(AutoBidderRule.PLACEMENT_CHOICES):
            continue
        grouped.setdefault(campaign_id, {})[article_id] = (bid_kopecks, placement)

    payload = []
    for campaign_id, article_bids in grouped.items():
        nm_bids = [
            {
                "nm_id": int(article_id),
                "bid_kopecks": bid_kopecks,
                "placement": placement,
            }
            for article_id, (bid_kopecks, placement) in article_bids.items()
        ]
        if nm_bids:
            payload.append({"advert_id": int(campaign_id), "nm_bids": nm_bids})
    return {"bids": payload}


@locked_write("autobidder")
def send_bid_updates(rule, decisions):
    payload = build_bid_payload(rule, decisions)
    if not payload["bids"]:
        return {"skipped": "Нет решений с подтверждённой фактической ставкой"}
    return wb_request(
        "PATCH",
        BIDS_UPDATE_URL,
        rule.token.wb_api_token,
        json=payload,
        timeout=40,
        expected=(200, 204),
        use_cache=False,
    )


def fetch_daily_spend(rule):
    today = timezone.localdate()
    if is_demo_token(rule.token):
        value = (
            Statics.objects.filter(
                token=rule.token,
                date=today,
                article_number_WB__in=normalize_ids(rule.article_ids),
            ).aggregate(value=Sum("adv_expenses"))["value"]
            or 0
        )
        return Decimal(str(value)).quantize(MONEY_STEP)

    rows = []
    try:
        for campaign_batch in chunked(normalize_ids(rule.campaign_ids), 50):
            payload = wb_request(
                "GET",
                CAMPAIGN_STATS_URL,
                rule.token.wb_api_token,
                params={
                    "ids": ",".join(campaign_batch),
                    "beginDate": today.isoformat(),
                    "endDate": today.isoformat(),
                },
                timeout=40,
                expected=(200, 204),
                cache_ttl=60,
            )
            batch_rows = (
                []
                if payload is None
                else payload
                if isinstance(payload, list)
                else payload.get("adverts", [])
                if isinstance(payload, dict)
                else None
            )
            if not isinstance(batch_rows, list):
                raise AutobidderSafetyError(
                    "WB вернул неожиданный формат дневного расхода. Автобиддер заблокирован.",
                    code="daily_spend_invalid",
                )
            rows.extend(batch_rows)
    except WBAPIError as exc:
        raise AutobidderSafetyError(
            "Не удалось проверить расход за сегодня. Автобиддер заблокирован без изменения ставок.",
            code="daily_spend_unavailable",
        ) from exc

    total = Decimal("0.00")
    configured = set(normalize_ids(rule.campaign_ids))
    for row in rows:
        campaign_id = str(row.get("advertId") or row.get("advert_id") or "")
        if campaign_id and campaign_id not in configured:
            continue
        value = row.get("sum")
        if value is None:
            value = sum(number(day.get("sum")) for day in (row.get("days") or []))
        total += Decimal(str(value or 0))
    return total.quantize(MONEY_STEP, rounding=ROUND_HALF_UP)


def check_daily_budget(rule):
    validate_autobidder_rule(rule, require_operational=True)
    spent = fetch_daily_spend(rule)
    threshold = (rule.daily_budget * rule.budget_stop_percent / 100).quantize(MONEY_STEP)
    snapshot = {
        "date": timezone.localdate(),
        "spent": spent,
        "limit": rule.daily_budget,
        "stop_percent": rule.budget_stop_percent,
        "threshold": threshold,
        "remaining": max(Decimal("0.00"), rule.daily_budget - spent),
        "limit_reached": spent >= threshold,
    }
    rule.last_budget_spend = spent
    rule.last_budget_checked_at = timezone.now()
    if not getattr(rule, "_preview_only", False):
        rule.save(update_fields=["last_budget_spend", "last_budget_checked_at", "updated_at"])
    return snapshot


def _change_campaign_status(rule, campaign_id, url):
    return wb_request(
        "GET",
        url,
        rule.token.wb_api_token,
        params={"id": int(campaign_id)},
        timeout=40,
        expected=(200, 204),
        use_cache=False,
    )


def pause_campaigns_for_budget(rule, campaign_ids=None):
    states = fetch_campaign_states(rule)
    paused = []
    errors = []
    selected_ids = normalize_ids(campaign_ids) or normalize_ids(rule.campaign_ids)
    configured_ids = set(normalize_ids(rule.campaign_ids))
    for campaign_id in selected_ids:
        if campaign_id not in configured_ids:
            continue
        state = states.get(campaign_id)
        if state is None:
            errors.append(f"кампания {campaign_id} не найдена")
            continue
        if state.get("status") != 9:
            continue
        try:
            if not is_demo_token(rule.token):
                _change_campaign_status(rule, campaign_id, CAMPAIGN_PAUSE_URL)
                time.sleep(0.22)
            paused.append(campaign_id)
        except WBAPIError:
            errors.append(f"не удалось приостановить кампанию {campaign_id}")

    existing = normalize_ids(rule.budget_paused_campaign_ids)
    rule.budget_paused_campaign_ids = normalize_ids(existing + paused)
    if paused:
        rule.budget_paused_on = timezone.localdate()
    rule.save(update_fields=["budget_paused_campaign_ids", "budget_paused_on", "updated_at"])
    return {"paused_campaign_ids": paused, "errors": errors}


def resume_budget_paused_campaigns(rule):
    paused_ids = normalize_ids(rule.budget_paused_campaign_ids)
    if not paused_ids:
        return {"resumed_campaign_ids": [], "errors": []}
    if rule.budget_paused_on and rule.budget_paused_on >= timezone.localdate():
        return {"resumed_campaign_ids": [], "errors": [], "waiting_until": rule.budget_paused_on + timedelta(days=1)}
    states = fetch_campaign_states(rule)
    resumed = []
    remaining = []
    errors = []
    for campaign_id in paused_ids:
        state = states.get(campaign_id)
        if state is None:
            remaining.append(campaign_id)
            errors.append(f"кампания {campaign_id} не найдена")
            continue
        if state.get("status") == 9:
            resumed.append(campaign_id)
            continue
        if state.get("status") != 11:
            remaining.append(campaign_id)
            continue
        try:
            if not is_demo_token(rule.token):
                _change_campaign_status(rule, campaign_id, CAMPAIGN_START_URL)
                time.sleep(0.22)
            resumed.append(campaign_id)
        except WBAPIError:
            remaining.append(campaign_id)
            errors.append(f"не удалось возобновить кампанию {campaign_id}")

    rule.budget_paused_campaign_ids = remaining
    if not remaining:
        rule.budget_paused_on = None
    rule.save(update_fields=["budget_paused_campaign_ids", "budget_paused_on", "updated_at"])
    return {"resumed_campaign_ids": resumed, "errors": errors}


def monitor_autobidder_budget(rule):
    budget = check_daily_budget(rule)
    today = timezone.localdate()
    action = {"paused_campaign_ids": [], "resumed_campaign_ids": [], "errors": []}
    if budget["limit_reached"]:
        pause_result = pause_campaigns_for_budget(rule)
        action.update(pause_result)
        if pause_result.get("paused_campaign_ids") or pause_result.get("errors"):
            _log_budget_pause(rule, budget, pause_result)
        status = "budget_paused"
    elif rule.budget_paused_on and rule.budget_paused_on < today:
        if rule.auto_resume_after_budget:
            action.update(resume_budget_paused_campaigns(rule))
            status = "resumed" if action["resumed_campaign_ids"] else "waiting_resume"
        else:
            status = "manual_resume_required"
    else:
        status = "within_budget"
    return {"status": status, "budget": budget, **action}


def ensure_rule_budget_available(rule, prepared):
    """Останавливает production-запуск и кампании, если защитный порог уже достигнут."""
    budget = (prepared or {}).get("budget") or {}
    if not budget.get("limit_reached"):
        return budget
    pause_result = pause_campaigns_for_budget(rule, (prepared or {}).get("active_campaign_ids"))
    if pause_result.get("paused_campaign_ids") or pause_result.get("errors"):
        _log_budget_pause(rule, budget, pause_result)
    details = "; ".join(pause_result.get("errors") or [])
    message = (
        f"Дневной расход {budget.get('spent')} ₽ достиг защитного порога "
        f"{budget.get('threshold')} ₽. Кампании остановлены, ставки не изменялись."
    )
    if details:
        message += f" {details}"
    raise AutobidderSafetyError(message, code="daily_budget_exceeded")


def enforce_daily_budget_guard(rule):
    """Совместимый вход для отдельной Celery-задачи бюджетного контроля."""
    return monitor_autobidder_budget(rule)


def _create_run_logs(rule, decisions, status, external_error=""):
    log_ids = []
    for item in decisions:
        item_status = status if item.get("actionable") is not False else "blocked"
        log = AutoBidderLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            campaign_id=item.get("campaign_id", ""),
            article_id=item.get("article_id", ""),
            old_bid=item["old_bid"],
            new_bid=item["new_bid"],
            decision=item["decision"],
            metrics=item["metrics"],
            status=item_status,
            error=external_error if item.get("actionable") is not False else item["decision"],
        )
        log_ids.append(log.id)
    return log_ids


def _log_budget_pause(rule, budget, pause_result):
    message = (
        f"Дневной расход {budget['spent']} ₽ достиг защитного порога {budget['threshold']} ₽; "
        "кампания приостановлена"
    )
    campaign_ids = pause_result.get("paused_campaign_ids") or ([""] if pause_result.get("errors") else [])
    for campaign_id in campaign_ids:
        AutoBidderLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            campaign_id=campaign_id,
            old_bid=Decimal("0.00"),
            new_bid=Decimal("0.00"),
            decision=message,
            metrics={"daily_spend": float(budget["spent"]), "budget_threshold": float(budget["threshold"])},
            status="budget_paused",
            error="; ".join(pause_result.get("errors") or []),
        )


def run_autobidder_rule(rule, *, dry_run=True, prepared=None):
    from unit_economics.strategies import CommercialGuard

    prepared = prepared or prepare_autobidder_run(rule)
    decisions = CommercialGuard(rule.token).apply(list(prepared.get("decisions") or []), "autobidder")
    budget = prepared.get("budget") or {}
    external_error = ""

    if dry_run:
        status = "budget_paused" if budget.get("limit_reached") else "preview"
    elif not rule.is_enabled:
        status = "skipped"
        external_error = "Правило выключено"
    elif budget.get("limit_reached"):
        pause_result = pause_campaigns_for_budget(rule)
        _log_budget_pause(rule, budget, pause_result)
        status = "budget_paused"
        external_error = (
            f"Дневной расход достиг {budget.get('spent')} ₽. Защитный порог — {budget.get('threshold')} ₽. "
            "Изменение ставок остановлено."
        )
        if pause_result.get("errors"):
            external_error += " " + "; ".join(pause_result["errors"])
    else:
        if rule.budget_paused_on and rule.budget_paused_on < timezone.localdate() and rule.auto_resume_after_budget:
            resume_budget_paused_campaigns(rule)
        actionable = [item for item in decisions if item.get("actionable") is not False]
        if not actionable:
            status = "skipped"
            external_error = "Нет решений с подтверждённой фактической ставкой WB"
        elif is_demo_token(rule.token):
            status = "applied"
        else:
            try:
                response = send_bid_updates(rule, actionable)
                status = "skipped" if response and response.get("skipped") else "processing"
                external_error = response.get("skipped", "") if isinstance(response, dict) else ""
            except WBAPIError as exc:
                status = "error"
                external_error = str(exc)

    if dry_run and getattr(rule, "_preview_only", False):
        return {"decisions": decisions, "status": status, "budget": budget, "external_error": "", "log_ids": []}
    log_ids = _create_run_logs(rule, decisions, status, external_error)
    rule.last_run_at = timezone.now()
    update_fields = ["last_run_at", "updated_at"]
    if status == "applied":
        rule.last_applied_at = timezone.now()
        rule.last_snapshot_key = prepared.get("snapshot_key") or ""
        update_fields.extend(["last_applied_at", "last_snapshot_key"])
    rule.save(update_fields=update_fields)
    return {
        "decisions": decisions,
        "status": status,
        "external_error": external_error,
        "budget": budget,
        "log_ids": log_ids,
        "snapshot_key": prepared.get("snapshot_key") or "",
        "date_from": prepared.get("date_from"),
        "date_to": prepared.get("date_to"),
        "confirmation_pending": status == "processing",
    }


def latest_autobidder_logs(user, limit=20):
    return list(
        AutoBidderLog.objects.filter(token__in=get_accessible_wb_tokens(user))
        .select_related("token", "rule")
        .order_by("-created_at")[:limit]
        .values(
            "created_at",
            "token__token_name",
            "campaign_id",
            "article_id",
            "old_bid",
            "new_bid",
            "decision",
            "metrics",
            "status",
            "error",
        )
    )
