from accounts.usage import public_data_authorized, usage_summary
from workspaces.access import workspace_billing_user
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median

from celery.result import AsyncResult
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db.models import Sum
from django.http import JsonResponse
from kombu.exceptions import OperationalError
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasSearchSeoAccess, json_safe, parse_payload
from common.wb_api import (
    WBAPIError,
    get_accessible_wb_tokens,
    get_user_wb_token,
    inspect_wb_token_permissions,
    is_demo_token,
    parse_date_pair,
    wb_request,
)
from statistics_app.models import Statics
from workspaces.services import ensure_token_role

from .models import SeoTrackingRule
from .services import latest_seo_snapshots, serialize_seo_rule, upsert_seo_rule
from .tasks import execute_seo_tracker


SEARCH_TEXTS_URL = "https://seller-analytics-api.wildberries.ru/api/v2/search-report/product/search-texts"


def _fallback_search_rows(user, date_from, date_to, article=None, token=None):
    queryset = Statics.objects.filter(date__range=(date_from, date_to))
    if token is not None:
        queryset = queryset.filter(token=token)
    else:
        queryset = queryset.filter(token__in=get_accessible_wb_tokens(user))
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
                "data_quality": "estimated",
            }
            for index, (word, views) in enumerate(counter.most_common(20))
        ],
        "products": list(products),
    }


def _number(value, default=None):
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


def _first_present(data, *keys):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _rounded(value, digits=2):
    return round(value, digits) if value is not None else None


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
            "frequency": None,
            "views": None,
            "clicks": None,
            "ctr": None,
            "cpc": None,
            "sum": None,
            "open_card_count": None,
            "add_to_cart_count": None,
            "cr1": None,
            "orders_count": None,
            "cr2": None,
            "avg_position": None,
            "visibility": None,
        }
    )

    for day_data in (ad_keywords_payload or {}).get("keywords", []):
        for keyword_stat in day_data.get("stats", []):
            keyword = str(keyword_stat.get("keyword") or "").strip()
            if not keyword:
                continue
            stats = keywords_stats[keyword]
            stats["views"] = (stats["views"] or 0) + _number(keyword_stat.get("views"), 0)
            stats["clicks"] = (stats["clicks"] or 0) + _number(keyword_stat.get("clicks"), 0)
            stats["sum"] = (stats["sum"] or 0) + _number(keyword_stat.get("sum"), 0)

    for keyword, stats in keywords_stats.items():
        if stats["views"] is not None and stats["views"] > 0:
            stats["ctr"] = stats["clicks"] / stats["views"] * 100
        if stats["clicks"] is not None and stats["clicks"] > 0:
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
        stats["frequency"] = _current_metric(_first_present(keyword_data, "frequency"))
        stats["avg_position"] = _current_metric(_first_present(keyword_data, "avgPosition", "avg_position"))
        stats["open_card_count"] = _current_metric(_first_present(keyword_data, "openCard", "open_card_count"))
        stats["add_to_cart_count"] = _current_metric(_first_present(keyword_data, "addToCart", "add_to_cart_count"))
        stats["cr1"] = _current_metric(_first_present(keyword_data, "openToCart", "cr1"))
        stats["orders_count"] = _current_metric(_first_present(keyword_data, "orders", "orders_count"))
        stats["cr2"] = _current_metric(_first_present(keyword_data, "cartToOrder", "cr2"))
        stats["visibility"] = _current_metric(keyword_data.get("visibility"))

    sorted_keywords = sorted(
        keywords_stats.items(),
        key=lambda item: (item[1]["views"] or 0, item[1]["frequency"] or 0, item[1]["open_card_count"] or 0),
        reverse=True,
    )
    total_sum = sum((stats["sum"] or 0) for _, stats in sorted_keywords)

    queries = []
    for index, (keyword, stats) in enumerate(sorted_keywords, start=1):
        cost_percent = stats["sum"] / total_sum * 100 if stats["sum"] is not None and total_sum > 0 else None
        queries.append(
            {
                "query": keyword,
                "rank_hint": index,
                "frequency": _rounded(stats["frequency"]),
                "views": _rounded(stats["views"]),
                "clicks": _rounded(stats["clicks"]),
                "ctr": _rounded(stats["ctr"]),
                "cpc": _rounded(stats["cpc"]),
                "sum": _rounded(stats["sum"]),
                "cost_percent": _rounded(cost_percent),
                "open_card_count": _rounded(stats["open_card_count"]),
                "add_to_cart_count": _rounded(stats["add_to_cart_count"]),
                "cr1": _rounded(stats["cr1"]),
                "orders_count": _rounded(stats["orders_count"]),
                "cr2": _rounded(stats["cr2"]),
                "avg_position": _rounded(stats["avg_position"]),
                "visibility": _rounded(stats["visibility"]),
                "source": "wb_search_report",
                "data_quality": "actual",
            }
        )
    return {"queries": queries, "total_sum": round(total_sum, 2)}


def _fetch_search_texts(token, article, date_from, date_to, *, limit=30, basic_token=False):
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
        "limit": max(1, min(100, int(limit))),
    }
    return wb_request(
        "POST",
        SEARCH_TEXTS_URL,
        token.wb_api_token,
        json=payload,
        cache_ttl=3600 if basic_token else 20,
    )


@api_view(["POST"])
@permission_classes([HasSearchSeoAccess])
def search_queries_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    article = data.get("article")
    token_id = data.get("token_id")
    external_error = None
    comparison_error = None
    period_days = max(1, (date_to - date_from).days + 1)
    previous_to = date_from - timedelta(days=1)
    previous_from = previous_to - timedelta(days=period_days - 1)

    try:
        token = get_user_wb_token(request.user, token_id)
    except (ValidationError, ValueError):
        token = None

    queries = []
    previous_queries = []
    total_sum = 0
    source = "local_stats"
    if token and article and not is_demo_token(token):
        try:
            token_info = inspect_wb_token_permissions(token.wb_api_token)
            report_limit = 30
            basic_token = token_info.get("token_type") == "basic"
            processed = _process_keywords_data(
                _fetch_search_texts(
                    token,
                    article,
                    date_from,
                    date_to,
                    limit=report_limit,
                    basic_token=basic_token,
                )
            )
            queries = processed["queries"]
            total_sum = processed["total_sum"]
            source = "wb_search_report"
            if basic_token:
                comparison_error = (
                    "Для Basic Token предыдущий период взят из локальной базы: "
                    "официальный Search Report доступен не чаще одного раза в час."
                )
            else:
                try:
                    previous_processed = _process_keywords_data(
                        _fetch_search_texts(token, article, previous_from, previous_to, limit=report_limit)
                    )
                    previous_queries = previous_processed["queries"]
                except (WBAPIError, TypeError, ValueError) as exc:
                    comparison_error = str(exc)
        except WBAPIError as exc:
            external_error = str(exc)
        except (TypeError, ValueError) as exc:
            external_error = str(exc)

    fallback = _fallback_search_rows(request.user, date_from, date_to, article, token)
    previous_fallback = _fallback_search_rows(request.user, previous_from, previous_to, article, token)
    if not queries:
        queries = fallback["queries"]
    if not previous_queries:
        previous_queries = previous_fallback["queries"]

    previous_map = {
        str(item.get("query") or item.get("text") or item.get("searchText") or "").strip().lower(): item
        for item in previous_queries
    }
    for item in queries:
        key = str(item.get("query") or item.get("text") or item.get("searchText") or "").strip().lower()
        item["previous"] = previous_map.get(key)

    peer_benchmarks = {}
    for field in ("frequency", "avg_position", "open_card_count", "cr1", "orders_count", "cr2", "visibility", "ctr", "cpc"):
        values = [float(item[field]) for item in queries if item.get(field) is not None]
        peer_benchmarks[field] = median(values) if values else None

    return JsonResponse(
        json_safe(
            {
                "success": True,
                "source": source,
                "external_error": external_error,
                "comparison_error": comparison_error,
                "date_from": date_from,
                "date_to": date_to,
                "previous_date_from": previous_from,
                "previous_date_to": previous_to,
                "queries": queries[:50],
                "peer_benchmarks": peer_benchmarks,
                "query_medians": peer_benchmarks,
                "available_metrics": {
                    "search": True,
                    "advertising": any(item.get("views") is not None for item in queries),
                },
                "total_sum": total_sum,
                "products": fallback["products"],
            }
        )
    )


@api_view(["GET", "POST", "DELETE"])
@permission_classes([HasSearchSeoAccess])
def seo_tracker_rules_api(request):
    if request.method == "GET":
        rules = [
            serialize_seo_rule(rule)
            for rule in SeoTrackingRule.objects.select_related("token").filter(token__in=get_accessible_wb_tokens(request.user)).order_by("article_id", "name")
        ]
        return JsonResponse(json_safe({"success": True, "remaining": (usage_summary(workspace_billing_user(request.user)) or {}).get("remaining"), "search_enabled": public_data_authorized("search"), "rules": rules, "snapshots": latest_seo_snapshots(request.user)}))

    data = parse_payload(request)
    if request.method == "DELETE":
        try:
            rule = SeoTrackingRule.objects.get(
                pk=data.get("rule_id"),
                token__in=get_accessible_wb_tokens(request.user),
            )
            ensure_token_role(request.user, rule.token, "search_seo")
            rule.delete()
        except (ObjectDoesNotExist, ValidationError, ValueError) as exc:
            return JsonResponse({"success": False, "error": str(exc)}, status=404)
        return JsonResponse({"success": True})
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "search_seo")
        rule = upsert_seo_rule(request.user, token, data)
    except (ObjectDoesNotExist, ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_seo_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasSearchSeoAccess])
def seo_tracker_run_api(request):
    data = parse_payload(request)
    try:
        rule = SeoTrackingRule.objects.select_related("token").get(
            id=data.get("rule_id"),
            token__in=get_accessible_wb_tokens(request.user),
        )
        ensure_token_role(request.user, rule.token, "search_seo")
        if not public_data_authorized("search"):
            return JsonResponse({"success": False, "code": "source_disabled",
                                 "error": "Проверка позиции отключена. Откройте отчёт WB по запросам."}, status=409)
        task = execute_seo_tracker.apply_async(args=[rule.id, request.user.id], queue="automation", expires=300)
        cache.set(f"seo-tracker-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse(
            {"success": False, "error": "Очередь SEO-трекера временно недоступна", "code": "queue_unavailable"},
            status=503,
        )
    except (ObjectDoesNotExist, ValidationError, ValueError, WBAPIError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse({"success": True, "task_id": task.id, "task_status": "pending"}, status=202)


@api_view(["GET"])
@permission_classes([HasSearchSeoAccess])
def seo_tracker_task_api(request, task_id):
    if cache.get(f"seo-tracker-task-owner:{task_id}") != request.user.id:
        return JsonResponse({"success": False, "error": "Задача не найдена", "code": "not_found"}, status=404)
    task = AsyncResult(task_id)
    if task.state == "SUCCESS":
        result = task.result or {}
        status = 200 if result.get("success", True) else 409
        return JsonResponse(json_safe({"task_status": "success", **result}), status=status)
    if task.state == "FAILURE":
        return JsonResponse(
            {"success": False, "task_status": "failure", "error": str(task.result)[:2000]},
            status=502,
        )
    return JsonResponse(
        {
            "success": True,
            "task_status": "pending",
            "progress": "Проверяем обезличенную выдачу WB по ключевым фразам",
        }
    )
