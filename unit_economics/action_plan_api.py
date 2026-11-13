from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import (
    HasRepricerAccess,
    HasAutobidderAccess,
    json_safe,
    parse_payload,
)
from common.wb_api import get_user_wb_token, WBAPIError
from promotion_tools.services import AutobidderSafetyError
from workspaces.automation import AutomationBlocked
from workspaces.services import ensure_token_role
from .action_plans import advance_plan, plan_data, prepare_plan
from .models import CommercialActionPlan, ProductExecutionLock
from .lock_recovery import recover_lock


@api_view(["GET", "POST"])
@permission_classes([HasRepricerAccess, HasAutobidderAccess])
def action_plans_api(request):
    data = request.GET if request.method == "GET" else parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        for kind in ("repricer", "autobidder"):
            ensure_token_role(request.user, token, kind)
        if request.method == "GET":
            query = CommercialActionPlan.objects.filter(token=token)
            if data.get("article"):
                query = query.filter(article_number=data["article"])
            locks = ProductExecutionLock.objects.filter(token=token).exclude(owner="")
            if data.get("article"):
                locks = locks.filter(article_number=data["article"])
            return JsonResponse(
                {
                    "success": True,
                    "locks": json_safe(
                        list(
                            locks.values(
                                "article_number", "owner", "reference", "acquired_at"
                            )
                        )
                    ),
                    "plans": [
                        plan_data(plan) for plan in query.order_by("-created_at")[:50]
                    ],
                }
            )
        if data.get("action") == "recover_writer":
            return JsonResponse(
                {
                    "success": True,
                    "recovery": recover_lock(token, data.get("article"), request.user),
                }
            )
        if data.get("action") == "prepare":
            plan = prepare_plan(
                token, request.user, data.get("article"), data.get("order")
            )
        else:
            plan = CommercialActionPlan.objects.get(pk=data.get("id"), token=token)
            action = data.get("action")
            if action not in ("advance", "reconcile", "cancel"):
                raise ValidationError("Неизвестное действие.")
            plan = advance_plan(
                plan.id,
                request.user,
                revision=data.get("revision"),
                confirmed=data.get("confirmed") is True,
                reconcile_only=action == "reconcile",
                cancel=action == "cancel",
            )
        return JsonResponse(json_safe({"success": True, "plan": plan_data(plan)}))
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (WBAPIError, AutobidderSafetyError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=502)
    except AutomationBlocked as exc:
        return JsonResponse(
            {"success": False, "error": str(exc), "code": exc.code}, status=409
        )
    except (
        ValidationError,
        ValueError,
        TypeError,
        CommercialActionPlan.DoesNotExist,
        ProductExecutionLock.DoesNotExist,
    ) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
