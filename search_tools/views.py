from collections import Counter

from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_user_wb_token, is_demo_token, parse_date_pair, wb_request
from statistics_app.models import Statics

from .models import SeoTrackingRule
from .services import latest_seo_snapshots, run_seo_tracking_rule, serialize_seo_rule, upsert_seo_rule


SEARCH_TEXTS_URL = "https://seller-analytics-api.wildberries.ru/api/analytics/v1/search-report/product/search-texts"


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
        "queries": [{"query": word, "views": views, "rank_hint": index + 1} for index, (word, views) in enumerate(counter.most_common(20))],
        "products": list(products),
    }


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
    source = "local_stats"
    if token and article and not is_demo_token(token):
        try:
            response = wb_request(
                "GET",
                SEARCH_TEXTS_URL,
                token.wb_api_token,
                params={"nmID": article, "dateFrom": date_from.isoformat(), "dateTo": date_to.isoformat()},
            )
            data_block = response.get("data", response) if isinstance(response, dict) else response
            queries = data_block.get("items") if isinstance(data_block, dict) else data_block
            queries = queries or []
            source = "wb_search_report"
        except WBAPIError as exc:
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
