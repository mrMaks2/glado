from django.core.exceptions import ValidationError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token, parse_date_pair
from .services import build_external_analytics, read_finance_summary


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def finance_summary_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
    except ValidationError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    result = read_finance_summary(request.user, token, date_from, date_to)
    result.update({"success": True, "date_from": date_from, "date_to": date_to})
    if not result["is_loaded"]:
        result["message"] = "Финансовые данные за выбранный период еще не загружены ежедневной задачей."
    return JsonResponse(json_safe(result))


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def external_analytics_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
    except ValidationError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    result = build_external_analytics(request.user, token, date_from, date_to)
    return JsonResponse(json_safe({"success": True, "date_from": date_from, "date_to": date_to, **result}))
