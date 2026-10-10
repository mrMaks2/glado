from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from catalog.models import ProductVariant
from common.frontend_api import HasLeftoversAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token
from workspaces.services import ensure_token_role
from .models import PurchaseDraft, PurchaseOrder, Supplier
from .planning import quantity
from .procurement import (
    build_scenarios,
    order_data,
    save_draft,
    save_order,
    supplier_data,
)


@api_view(["GET", "POST"])
@permission_classes([HasLeftoversAccess])
def procurement_api(request):
    data = request.GET if request.method == "GET" else parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "leftovers")
        if request.method == "GET":
            return JsonResponse(
                json_safe(
                    {
                        "success": True,
                        "suppliers": [
                            supplier_data(supplier)
                            for supplier in Supplier.objects.filter(token=token)
                        ],
                        "orders": [
                            {
                                **order_data(order),
                                "history": list(
                                    order.history.values(
                                        "revision", "snapshot", "created_at"
                                    )
                                ),
                            }
                            for order in PurchaseOrder.objects.filter(
                                token=token
                            ).order_by("-updated_at")[:200]
                        ],
                        "drafts": list(
                            PurchaseDraft.objects.filter(token=token)
                            .order_by("-created_at")
                            .values("id", "name", "revision", "inputs", "scenarios")[
                                :100
                            ]
                        ),
                        "variants": list(
                            ProductVariant.objects.filter(
                                cabinet_product__cabinet__token=token
                            ).values(
                                "external_id",
                                "size",
                                "cabinet_product__product__external_id",
                            )
                        ),
                    }
                )
            )
        action = data.get("action")
        if action == "supplier":
            name = str(data.get("name") or "").strip()
            if not name or len(name) > 200:
                raise ValidationError("Укажите название поставщика до 200 символов.")
            values = {
                "contact": str(data.get("contact", ""))[:500],
                "lead_time_days": int(
                    quantity(
                        data.get("lead_time_days", 14),
                        "lead_time_days",
                        maximum=180,
                        integer=True,
                    )
                ),
                "pack_size": int(
                    quantity(
                        data.get("pack_size", 1), "pack_size", minimum=1, integer=True
                    )
                ),
                "minimum_order": int(
                    quantity(
                        data.get("minimum_order", 1),
                        "minimum_order",
                        minimum=1,
                        integer=True,
                    )
                ),
            }
            with transaction.atomic():
                type(token).objects.select_for_update().get(pk=token.pk)
                supplier, _ = Supplier.objects.update_or_create(
                    token=token, name=name, defaults=values
                )
            result = {"supplier": supplier_data(supplier)}
        elif action == "order":
            result = {"order": save_order(token, request.user, data)}
        elif action == "draft":
            result = {"draft": save_draft(token, request.user, data)}
        elif action == "plan":
            result = {"scenarios": build_scenarios(token, data)}
        else:
            raise ValidationError("Неизвестное действие.")
        return JsonResponse(json_safe({"success": True, **result}))
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (
        ValidationError,
        ValueError,
        TypeError,
        Supplier.DoesNotExist,
        PurchaseOrder.DoesNotExist,
    ) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
