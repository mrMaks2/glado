import csv
from io import StringIO

from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from rest_framework.decorators import api_view, permission_classes

from catalog.services import normalized_article_ids
from common.frontend_api import HasLeftoversAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token
from .procurement import build_scenarios
from workspaces.services import ensure_token_role
from django.core.exceptions import PermissionDenied


@api_view(["POST"])
@permission_classes([HasLeftoversAccess])
def purchase_plan_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "leftovers")
        items = data.get("products")
        known = set(normalized_article_ids(token))
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or str(item.get("article")) not in known
            for item in items
        ):
            raise ValidationError("Выберите товары из указанного кабинета.")
        scenarios = build_scenarios(token, data)
        result = scenarios["base"]
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (ValidationError, ValueError, TypeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    if data.get("export") == "csv":
        buffer = StringIO()
        writer = csv.writer(buffer, delimiter=";")
        writer.writerow(
            [
                "Артикул",
                "Количество",
                "Закупка за единицу",
                "Стоимость",
                "Ожидаемая дата",
                "Не профинансировано",
                "Направление",
            ]
        )
        for row in result["rows"]:
            destination = row["destination"]
            if destination.startswith(("=", "+", "-", "@", "\t", "\r")):
                destination = "'" + destination
            writer.writerow(
                [
                    row["article"],
                    row["quantity"],
                    row["purchase_cost"],
                    row["amount"],
                    row["arrival_date"],
                    row["unfunded_quantity"],
                    destination,
                ]
            )
        response = HttpResponse(
            "\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = (
            'attachment; filename="glado-purchase-plan.csv"'
        )
        return response
    return JsonResponse(json_safe({"success": True, "plan": result, "scenarios": scenarios}))
