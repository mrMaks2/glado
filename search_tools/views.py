from collections import Counter, defaultdict

from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_user_wb_token, is_demo_token, parse_date_pair, wb_request
from statistics_app.models import Statics

from .models import SeoTrackingRule
from .services import latest_seo_snapshots, run_seo_tracking_rule, serialize_seo_rule, upsert_seo_rule


SEARCH_TEXTS_URL = "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts"


def _fallback_search_rows(user, date_from, date_to, article=None):
    queryset = Statics.objects.filter(user=user, date__range=(date_from, date_to))
    if article:
        queryset = queryset.filter(article_number_WB=str(article))
    rows = queryset.values("article_number_WB", "product_name").annotate(views=Sum("total_views"), clicks=Sum("total_clicks"), orders=Sum("total_num_orders"))
    counter = Counter()
    products = []
    for row in rows:
        words = [word.strip(".,:;!?()[]").lower() for word in row["product_name"].split()]
        for word in words:
            if len(word) >= 4:
                counter[word] += row.get("views") or 0
        products.append(row)
    return {
        "queries": [
            {
                "query": word,
                "frequency": views,
                "views": views,
                "rank_hint": index + 1,
                "source": "local_stats",
            }
            for index, (word, views) in enumerate(counter.most_common(20))
        ],
        "products": list(products),
    }


def _number(value, default=0):
    try:
        if value in ("", None):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _current_metric(value):
    if isinstance(value, dict):
        return _number(value.get("current"))
    return _number(value)


def _extract_search_items(payload):
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") or payload
    if isinstance(data, dict):
        items = data.get("items") or data.get("keywords") or data.get("searchTexts") or []
    else:
        items = data
    return items if isinstance(items, list) else []


def _process_keywords_data(search_payload, ad_keywords_payload=None):
    keywords_stats = defaultdict(
        lambda: {
            "frequency": 0,
            "views": 0,
            "clicks": 0,
            "ctr": 0,
            "cpc": 0,
            "sum": 0,
            "open_card_count": 0,
            "add_to_cart_count": 0,
            "cr1": 0,
            "orders_count": 0,
            "cr2": 0,
            "avg_position": 0,
            "visibility": 0,
        }
    )

    for day_data in (ad_keywords_payload or {}).get("keywords", []):
        for keyword_stat in day_data.get("stats", []):
            keyword = str(keyword_stat.get("keyword") or "").strip()
            if not keyword:
                continue
            keywords_stats[keyword]["views"] += _number(keyword_stat.get("views"))
            keywords_stats[keyword]["clicks"] += _number(keyword_stat.get("clicks"))
            keywords_stats[keyword]["sum"] += _number(keyword_stat.get("sum"))

    for keyword, stats in keywords_stats.items():
        if stats["views"] > 0:
            stats["ctr"] = stats["clicks"] / stats["views"] * 100
        if stats["clicks"] > 0:
            stats["cpc"] = stats["sum"] / stats["clicks"]

    for keyword_data in _extract_search_items(search_payload):
        keyword = str(
            keyword_data.get("text")
            or keyword_data.get("query")
            or keyword_data.get("keyword")
            or keyword_data.get("searchText")
            or ""
        ).strip()
        if not keyword:
            continue
        stats = keywords_stats[keyword]
        stats["frequency"] = _current_metric(keyword_data.get("frequency"))
        stats["avg_position"] = _current_metric(keyword_data.get("avgPosition") or keyword_data.get("avg_position"))
        stats["open_card_count"] = _current_metric(keyword_data.get("openCard") or keyword_data.get("open_card_count"))
        stats["add_to_cart_count"] = _current_metric(keyword_data.get("addToCart") or keyword_data.get("add_to_cart_count"))
        stats["cr1"] = _current_metric(keyword_data.get("openToCart") or keyword_data.get("cr1"))
        stats["orders_count"] = _current_metric(keyword_data.get("orders") or keyword_data.get("orders_count"))
        stats["cr2"] = _current_metric(keyword_data.get("cartToOrder") or keyword_data.get("cr2"))
        stats["visibility"] = _current_metric(keyword_data.get("visibility"))

    sorted_keywords = sorted(
        keywords_stats.items(),
        key=lambda item: (item[1]["views"], item[1]["frequency"], item[1]["open_card_count"]),
        reverse=True,
    )
    total_sum = sum(stats["sum"] for _, stats in sorted_keywords)

    queries = []
    for index, (keyword, stats) in enumerate(sorted_keywords, start=1):
        cost_percent = stats["sum"] / total_sum * 100 if total_sum > 0 else 0
        queries.append(
            {
                "query": keyword,
                "rank_hint": index,
                "frequency": round(stats["frequency"], 2),
                "views": round(stats["views"], 2),
                "clicks": round(stats["clicks"], 2),
                "ctr": round(stats["ctr"], 2),
                "cpc": round(stats["cpc"], 2),
                "sum": round(stats["sum"], 2),
                "cost_percent": round(cost_percent, 2),
                "open_card_count": round(stats["open_card_count"], 2),
                "add_to_cart_count": round(stats["add_to_cart_count"], 2),
                "cr1": round(stats["cr1"], 2),
                "orders_count": round(stats["orders_count"], 2),
                "cr2": round(stats["cr2"], 2),
                "avg_position": round(stats["avg_position"], 2),
                "visibility": round(stats["visibility"], 2),
                "source": "wb_search_report",
            }
        )
    return {"queries": queries, "total_sum": round(total_sum, 2)}


def _fetch_search_texts(token, article, date_from, date_to):
    payload = {
        "currentPeriod": {
            "start": date_from.isoformat(),
            "end": date_to.isoformat(),
        },
        "nmIds": [int(article)],
        "topOrderBy": "openCard",
        "orderBy": {
            "field": "openCard",
            "mode": "desc",
        },
        "limit": 100,
    }
    return wb_request("POST", SEARCH_TEXTS_URL, token.wb_api_token, json=payload)


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def search_queries_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    article = data.get("article")
    token_id = data.get("token_id")
    external_error = None

    try:
        token = get_user_wb_token(request.user, token_id)
    except Exception:
        token = None

    queries = []
    total_sum = 0
    source = "local_stats"
    if token and article and not is_demo_token(token):
        try:
            processed = _process_keywords_data(_fetch_search_texts(token, article, date_from, date_to))
            queries = processed["queries"]
            total_sum = processed["total_sum"]
            source = "wb_search_report"
        except WBAPIError as exc:
            external_error = str(exc)
        except (TypeError, ValueError) as exc:
            external_error = str(exc)

    fallback = _fallback_search_rows(request.user, date_from, date_to, article)
    if not queries:
        queries = fallback["queries"]

    return JsonResponse(
        json_safe(
            {
                "success": True,
                "source": source,
                "external_error": external_error,
                "date_from": date_from,
                "date_to": date_to,
                "queries": queries[:50],
                "total_sum": total_sum,
                "products": fallback["products"],
            }
        )
    )


@api_view(["GET", "POST"])
@permission_classes([HasPremiumAccess])
def seo_tracker_rules_api(request):
    if request.method == "GET":
        rules = [
            serialize_seo_rule(rule)
            for rule in SeoTrackingRule.objects.select_related("token").filter(user=request.user).order_by("article_id", "name")
        ]
        return JsonResponse(json_safe({"success": True, "rules": rules, "snapshots": latest_seo_snapshots(request.user)}))

    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        rule = upsert_seo_rule(request.user, token, data)
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_seo_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def seo_tracker_run_api(request):
    data = parse_payload(request)
    try:
        rule = SeoTrackingRule.objects.select_related("token").get(id=data.get("rule_id"), user=request.user)
        snapshots = run_seo_tracking_rule(rule)
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "snapshots": snapshots, "rule": serialize_seo_rule(rule)}))
