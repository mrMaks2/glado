from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_user_wb_token, is_demo_token, parse_date_pair, wb_request
from statistics_app.models import Statics

from .models import AutoBidderRule
from .services import (
    get_or_create_autobidder_rule,
    latest_autobidder_logs,
    run_autobidder_rule,
    serialize_autobidder_rule,
    update_autobidder_rule,
)


CAMPAIGNS_COUNT_URL = "https://advert-api.wildberries.ru/adv/v1/promotion/count"
CAMPAIGNS_INFO_URL = "https://advert-api.wildberries.ru/adv/v1/promotion/adverts"


def _local_promotion_summary(user, date_from, date_to):
    rows = (
        Statics.objects.filter(user=user, date__range=(date_from, date_to))
        .values("article_number_WB", "product_name")
        .annotate(views=Sum("views_PK"), clicks=Sum("clicks_PK"), orders=Sum("orders_num_PK"), cost=Sum("adv_expenses"))
        .order_by("article_number_WB")
    )
    summary = {"views": 0, "clicks": 0, "orders": 0, "cost": 0}
    items = []
    for row in rows:
        views = row.get("views") or 0
        clicks = row.get("clicks") or 0
        orders = row.get("orders") or 0
        cost = row.get("cost") or 0
        cpc = cost / clicks if clicks else 0
        cpo = cost / orders if orders else 0
        items.append({**row, "cpc": round(cpc, 2), "cpo": round(cpo, 2)})
        summary["views"] += views
        summary["clicks"] += clicks
        summary["orders"] += orders
        summary["cost"] += cost
    summary["ctr"] = round(summary["clicks"] / summary["views"] * 100, 2) if summary["views"] else 0
    return {"summary": summary, "campaigns": [], "articles": items}


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def promotion_summary_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    result = _local_promotion_summary(request.user, date_from, date_to)
    source = "local_stats"
    external_error = None
    if not is_demo_token(token):
        try:
            campaigns_response = wb_request("GET", CAMPAIGNS_COUNT_URL, token.wb_api_token)
            campaign_groups = campaigns_response.get("adverts", []) if isinstance(campaigns_response, dict) else []
            ids = [item.get("advertId") for group in campaign_groups for item in group.get("advert_list", []) if item.get("advertId")]
            campaigns = []
            if ids:
                campaigns = wb_request("POST", CAMPAIGNS_INFO_URL, token.wb_api_token, json=ids[:50]) or []
            result["campaigns"] = campaigns if isinstance(campaigns, list) else []
            source = "wb_promotion"
        except WBAPIError as exc:
            external_error = str(exc)

    return JsonResponse(json_safe({"success": True, "source": source, "external_error": external_error, "date_from": date_from, "date_to": date_to, **result}))


@api_view(["GET", "POST"])
@permission_classes([HasPremiumAccess])
def autobidder_rules_api(request):
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                token = get_user_wb_token(request.user, token_id)
                rule = get_or_create_autobidder_rule(request.user, token)
                rules = [serialize_autobidder_rule(rule)]
            except Exception as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [
                serialize_autobidder_rule(rule)
                for rule in AutoBidderRule.objects.select_related("token").filter(user=request.user).order_by("token__token_name", "name")
            ]
        return JsonResponse(json_safe({"success": True, "rules": rules, "logs": latest_autobidder_logs(request.user)}))

    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        rule = get_or_create_autobidder_rule(request.user, token)
        rule = update_autobidder_rule(rule, data)
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_autobidder_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def autobidder_run_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        rule = get_or_create_autobidder_rule(request.user, token)
        result = run_autobidder_rule(rule, dry_run=bool(data.get("dry_run", True)))
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, **result, "rule": serialize_autobidder_rule(rule), "logs": latest_autobidder_logs(request.user)}))
