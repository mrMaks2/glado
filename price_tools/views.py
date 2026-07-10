from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token

from .models import RepricerRule
from .services import (
    get_or_create_repricer_rule,
    latest_repricer_logs,
    price_overview,
    run_repricer_rule,
    serialize_repricer_rule,
    update_repricer_rule,
)


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def prices_overview_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    overview = price_overview(request.user, token, data)
    return JsonResponse(json_safe({"success": True, **overview}))


@api_view(["GET", "POST"])
@permission_classes([HasPremiumAccess])
def repricer_rules_api(request):
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                token = get_user_wb_token(request.user, token_id)
                rule = get_or_create_repricer_rule(request.user, token)
                rules = [serialize_repricer_rule(rule)]
            except Exception as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [
                serialize_repricer_rule(rule)
                for rule in RepricerRule.objects.select_related("token").filter(user=request.user).order_by("token__token_name", "name")
            ]
        return JsonResponse(json_safe({"success": True, "rules": rules, "logs": latest_repricer_logs(request.user)}))

    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        rule = get_or_create_repricer_rule(request.user, token)
        rule = update_repricer_rule(rule, data)
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_repricer_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def repricer_run_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        rule = get_or_create_repricer_rule(request.user, token)
        result = run_repricer_rule(rule, dry_run=bool(data.get("dry_run", True)))
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, **result, "rule": serialize_repricer_rule(rule), "logs": latest_repricer_logs(request.user)}))
