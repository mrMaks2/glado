from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from common.wb_api import WBAPIError, number, wb_request
from statistics_app.models import Statics

from .models import AutoBidderLog, AutoBidderRule


BIDS_UPDATE_URL = "https://advert-api.wildberries.ru/api/advert/v1/bids"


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


def serialize_autobidder_rule(rule):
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
        "min_bid": rule.min_bid,
        "max_bid": rule.max_bid,
        "bid_step": rule.bid_step,
        "daily_budget": float(rule.daily_budget),
        "last_run_at": rule.last_run_at,
        "updated_at": rule.updated_at,
    }


def get_or_create_autobidder_rule(user, token):
    rule, _ = AutoBidderRule.objects.get_or_create(user=user, token=token, name="Автобиддер WB")
    return rule


def update_autobidder_rule(rule, data):
    rule.name = data.get("name") or rule.name
    rule.is_enabled = bool(data.get("is_enabled"))
    rule.strategy = data.get("strategy") or rule.strategy
    rule.campaign_ids = normalize_ids(data.get("campaign_ids"))
    rule.article_ids = normalize_ids(data.get("article_ids"))
    rule.target_cpo = Decimal(str(number(data.get("target_cpo"), rule.target_cpo)))
    rule.target_cpc = Decimal(str(number(data.get("target_cpc"), rule.target_cpc)))
    rule.min_bid = max(1, int(number(data.get("min_bid"), rule.min_bid)))
    rule.max_bid = max(rule.min_bid, int(number(data.get("max_bid"), rule.max_bid)))
    rule.bid_step = max(1, int(number(data.get("bid_step"), rule.bid_step)))
    rule.daily_budget = Decimal(str(number(data.get("daily_budget"), rule.daily_budget)))
    rule.save()
    return rule


def collect_article_metrics(rule, days=7):
    date_to = timezone.localdate() - timedelta(days=1)
    date_from = date_to - timedelta(days=max(1, int(days)) - 1)
    queryset = Statics.objects.filter(user=rule.user, token=rule.token, date__range=(date_from, date_to))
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


def clamp_bid(value, rule):
    return max(rule.min_bid, min(rule.max_bid, int(value)))


def calculate_bid(row, rule):
    clicks = number(row.get("clicks"))
    orders = number(row.get("orders"))
    cost = number(row.get("cost"))
    views = number(row.get("views"))
    ctr = clicks / views * 100 if views else 0
    cpc = cost / clicks if clicks else 0
    cpo = cost / orders if orders else 0
    current_bid = rule.min_bid
    step = rule.bid_step
    decision = "hold"

    if rule.strategy == "target_cpo":
        target = number(rule.target_cpo)
        if orders and cpo <= target * 0.85:
            current_bid += step
            decision = "increase: CPO ниже цели"
        elif cost and (not orders or cpo > target):
            current_bid -= step
            decision = "decrease: CPO выше цели"
    elif rule.strategy == "target_cpc":
        target = number(rule.target_cpc)
        if clicks and cpc <= target * 0.85:
            current_bid += step
            decision = "increase: CPC ниже цели"
        elif cost and (not clicks or cpc > target):
            current_bid -= step
            decision = "decrease: CPC выше цели"
    else:
        if ctr >= 1 and orders:
            current_bid += step
            decision = "increase: есть спрос и заказы"
        elif views and ctr < 0.4:
            current_bid -= step
            decision = "decrease: слабый CTR"

    return {
        "old_bid": rule.min_bid,
        "new_bid": clamp_bid(current_bid, rule),
        "decision": decision,
        "metrics": {
            "views": views,
            "clicks": clicks,
            "orders": orders,
            "cost": cost,
            "ctr": round(ctr, 2),
            "cpc": round(cpc, 2),
            "cpo": round(cpo, 2),
        },
    }


def build_bid_payload(rule, decisions):
    campaign_ids = normalize_ids(rule.campaign_ids)
    payload = []
    for campaign_id in campaign_ids:
        nm_bids = []
        for item in decisions:
            article = item.get("article_id")
            if article and str(article).isdigit():
                nm_bids.append({"nm_id": int(article), "bid_kopecks": int(item["new_bid"]) * 100, "placement": "search"})
        if nm_bids:
            payload.append({"advert_id": int(campaign_id), "nm_bids": nm_bids})
    return {"bids": payload}


def send_bid_updates(rule, decisions):
    payload = build_bid_payload(rule, decisions)
    if not payload["bids"]:
        return {"skipped": "campaign_ids or article_ids are empty"}
    return wb_request("PATCH", BIDS_UPDATE_URL, rule.token.wb_api_token, json=payload, timeout=40, expected=(200, 204))


def run_autobidder_rule(rule, *, dry_run=True):
    _, _, rows = collect_article_metrics(rule)
    campaign_ids = normalize_ids(rule.campaign_ids)
    decisions = []
    for row in rows:
        article_id = str(row.get("article_number_WB") or "")
        calculated = calculate_bid(row, rule)
        item = {
            "article_id": article_id,
            "campaign_id": campaign_ids[0] if campaign_ids else "",
            **calculated,
        }
        decisions.append(item)

    status = "preview" if dry_run else "planned"
    external_error = ""
    if not dry_run and rule.is_enabled:
        try:
            send_bid_updates(rule, decisions)
            status = "sent"
        except WBAPIError as exc:
            status = "error"
            external_error = str(exc)

    for item in decisions:
        AutoBidderLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            campaign_id=item.get("campaign_id", ""),
            article_id=item.get("article_id", ""),
            old_bid=item["old_bid"],
            new_bid=item["new_bid"],
            decision=item["decision"],
            metrics=item["metrics"],
            status=status,
            error=external_error,
        )

    rule.last_run_at = timezone.now()
    rule.save(update_fields=["last_run_at", "updated_at"])
    return {"decisions": decisions, "status": status, "external_error": external_error}


def latest_autobidder_logs(user, limit=20):
    return list(
        AutoBidderLog.objects.filter(user=user)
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
            "status",
            "error",
        )
    )
