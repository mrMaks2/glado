from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.decorators import api_view, permission_classes

from catalog.services import normalized_article_ids
from common.frontend_api import HasUnitEconomicsAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token
from workspaces.services import ensure_token_role
from workspaces.models import AuditEvent
from .models import ProductStrategy
from leftovers.planning import quantity


def serialize_strategy(strategy):
    return {
        "article_number": strategy.article_number,
        "token_id": strategy.token_id,
        "is_enabled": strategy.is_enabled,
        "minimum_profit": strategy.minimum_profit,
        "next_supply_date": strategy.next_supply_date,
        "safety_days": strategy.safety_days,
        "daily_demand": strategy.daily_demand,
        "updated_at": strategy.updated_at,
    }


@api_view(["GET", "POST"])
@permission_classes([HasUnitEconomicsAccess])
@transaction.atomic
def product_strategy_api(request):
    data = request.GET if request.method == "GET" else parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "unit_economics")
        if request.method == "GET":
            strategies = ProductStrategy.objects.filter(token=token)
            return JsonResponse(
                json_safe(
                    {
                        "success": True,
                        "strategies": [serialize_strategy(item) for item in strategies],
                    }
                )
            )
        article = str(data.get("article_number") or "").strip()
        if article not in normalized_article_ids(token):
            raise ValidationError("Выберите товар из кабинета.")
        minimum = quantity(
            data.get("minimum_profit", 0), "minimum_profit", maximum="9999999999.99"
        )
        safety = int(
            quantity(
                data.get("safety_days", 3), "safety_days", integer=True, maximum=60
            )
        )
        raw_date = data.get("next_supply_date")
        supply = parse_date(str(raw_date)) if raw_date else None
        if raw_date and (supply is None or supply < timezone.localdate()):
            raise ValidationError(
                "Дата будущей поставки должна быть не раньше сегодняшнего дня."
            )
        demand = (
            quantity(data["daily_demand"], "daily_demand", maximum="9999999999.99")
            if data.get("daily_demand") not in (None, "")
            else None
        )
        if data.get("is_enabled", True) not in (True, False):
            raise ValidationError("is_enabled должно быть логическим значением.")
        strategy, _ = ProductStrategy.objects.update_or_create(
            token=token,
            article_number=article,
            defaults={
                "minimum_profit": minimum,
                "safety_days": safety,
                "next_supply_date": supply,
                "daily_demand": demand,
                "is_enabled": data.get("is_enabled", True),
                "updated_by": request.user,
            },
        )
        if hasattr(token, "cabinet"):
            AuditEvent.objects.create(
                workspace=token.cabinet.workspace,
                actor=request.user,
                action="product_strategy_updated",
                entity_type="product",
                entity_id=article,
                reason="Изменены общие ограничения цены, рекламы и запаса.",
                after=json_safe(serialize_strategy(strategy)),
            )
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (ValidationError, ValueError, TypeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(
        json_safe({"success": True, "strategy": serialize_strategy(strategy)})
    )
