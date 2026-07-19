from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Max
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes

from accounts.entitlements import has_entitlement, plan_limit
from catalog.models import CabinetProduct, MarketplaceCabinet, ProductSnapshot, SyncState
from common.frontend_api import HasDashboardAccess, json_safe, parse_payload
from statistics_app.models import Statics
from unit_economics.models import ProductCost

from .models import AuditEvent, AutomationPolicy, AutomationRun, Membership, Notification
from .services import get_or_create_personal_workspace


User = get_user_model()


def _number(value):
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


def _metric(value, *, quality="actual", previous=None, unit=""):
    change = None
    if value is not None and previous not in (None, 0):
        change = float((_number(value) - _number(previous)) / abs(_number(previous)) * 100)
    return {
        "value": float(value) if isinstance(value, Decimal) else value,
        "previous": float(previous) if isinstance(previous, Decimal) else previous,
        "change": change,
        "quality": quality,
        "unit": unit,
    }


def _sum_present(rows, field):
    values = [getattr(row, field) for row in rows if getattr(row, field) is not None]
    return sum((_number(value) for value in values), Decimal("0")) if values else None


def _add_present(target, key, value):
    if value is None:
        return
    target[key] = (target[key] or 0) + value


def _summary(rows, costs):
    rows = list(rows)
    if not rows:
        return {"revenue": None, "orders": None, "ad_spend": None, "profit": None, "margin": None, "drr": None}
    revenue = _sum_present(rows, "total_sum_orders")
    orders = _sum_present(rows, "total_num_orders")
    ad_spend = _sum_present(rows, "adv_expenses")
    profit = Decimal("0")
    profit_complete = True
    for row in rows:
        cost = costs.get(str(row.article_number_WB))
        if cost is None:
            profit_complete = False
            continue
        if row.total_sum_orders is None or row.total_num_orders is None or row.adv_expenses is None:
            profit_complete = False
            continue
        gross = _number(row.total_sum_orders)
        row_orders = _number(row.total_num_orders)
        profit += gross - _number(row.adv_expenses) - cost * row_orders - gross * Decimal("0.06")
    return {
        "revenue": revenue,
        "orders": orders,
        "ad_spend": ad_spend,
        "profit": profit if profit_complete else None,
        "margin": (profit / revenue * 100) if profit_complete and revenue else None,
        "drr": (ad_spend / revenue * 100) if ad_spend is not None and revenue else None,
    }


def _costs_for_user(user):
    return {
        str(item.article_number): _number(item.cost_price) + _number(item.packaging_cost) + _number(item.other_cost)
        for item in ProductCost.objects.filter(user=user)
    }


def _cabinet_queryset(user):
    return MarketplaceCabinet.objects.filter(
        workspace__memberships__user=user,
        workspace__memberships__is_active=True,
        is_active=True,
    ).select_related("token", "workspace")


@api_view(["GET"])
@permission_classes([HasDashboardAccess])
def dashboard_api(request):
    workspace = get_or_create_personal_workspace(request.user)
    try:
        period_days = min(max(int(request.GET.get("period", 7)), 1), 90)
    except (TypeError, ValueError):
        period_days = 7
    end_date = timezone.localdate()
    start_date = end_date - timedelta(days=period_days - 1)
    previous_end = start_date - timedelta(days=1)
    previous_start = previous_end - timedelta(days=period_days - 1)
    cabinet_id = str(request.GET.get("cabinet_id") or "").strip()
    article_id = str(request.GET.get("article_id") or "").strip()

    cabinets = list(_cabinet_queryset(request.user).order_by("name"))
    token_ids = [cabinet.token_id for cabinet in cabinets]
    if cabinet_id:
        token_ids = [
            cabinet.token_id
            for cabinet in cabinets
            if str(cabinet.id) == cabinet_id or str(cabinet.token_id) == cabinet_id
        ]

    base = Statics.objects.filter(token_id__in=token_ids)
    if article_id:
        base = base.filter(article_number_WB=article_id)
    current_rows = list(base.filter(date__range=(start_date, end_date)))
    previous_rows = list(base.filter(date__range=(previous_start, previous_end)))
    costs = _costs_for_user(request.user)
    current = _summary(current_rows, costs)
    previous = _summary(previous_rows, costs)

    daily = {}
    for row in current_rows:
        bucket = daily.setdefault(row.date.isoformat(), {"date": row.date, "revenue": None, "orders": None, "ad_spend": None})
        _add_present(bucket, "revenue", row.total_sum_orders)
        _add_present(bucket, "orders", row.total_num_orders)
        _add_present(bucket, "ad_spend", row.adv_expenses)

    product_rows = {}
    for row in current_rows:
        item = product_rows.setdefault(
            str(row.article_number_WB),
            {
                "article_id": str(row.article_number_WB),
                "vendor_code": row.article_number_seller or "",
                "name": row.product_name or "",
                "image": row.img_url or "",
                "revenue": None,
                "orders": None,
                "ad_spend": None,
                "views": None,
                "clicks": None,
                "baskets": None,
            },
        )
        _add_present(item, "revenue", row.total_sum_orders)
        _add_present(item, "orders", row.total_num_orders)
        _add_present(item, "ad_spend", row.adv_expenses)
        _add_present(item, "views", row.total_views)
        _add_present(item, "clicks", row.total_clicks)
        _add_present(item, "baskets", row.total_basket)

    attention = []
    for item in product_rows.values():
        item["drr"] = item["ad_spend"] / item["revenue"] * 100 if item["ad_spend"] is not None and item["revenue"] else None
        item["ctr"] = item["clicks"] / item["views"] * 100 if item["clicks"] is not None and item["views"] else None
        item["cr"] = item["orders"] / item["baskets"] * 100 if item["orders"] is not None and item["baskets"] else None
        cost = costs.get(item["article_id"])
        item["profit"] = (
            float(_number(item["revenue"]) - _number(item["ad_spend"]) - cost * _number(item["orders"]) - _number(item["revenue"]) * Decimal("0.06"))
            if cost is not None and item["revenue"] is not None and item["ad_spend"] is not None and item["orders"] is not None
            else None
        )
        if item["drr"] is not None and item["drr"] >= 20:
            attention.append(
                {
                    "id": f"drr-{item['article_id']}",
                    "severity": "warning",
                    "kind": "advertising",
                    "title": f"ДРР {item['drr']:.1f}% у SKU {item['article_id']}",
                    "reason": "Расход рекламы превысил 20% выручки за выбранный период.",
                    "confidence": "high",
                    "article_id": item["article_id"],
                    "actions": [
                        {"label": "Открыть товар", "url": f"/products/{item['article_id']}"},
                        {"label": "Настроить автобиддер", "url": f"/autobidder?article={item['article_id']}"},
                    ],
                }
            )
        if item["profit"] is not None and item["profit"] < 0:
            attention.append(
                {
                    "id": f"profit-{item['article_id']}",
                    "severity": "critical",
                    "kind": "profit",
                    "title": f"SKU {item['article_id']} работает в минус",
                    "reason": "Расчётная прибыль отрицательная с учётом себестоимости, налога и рекламы.",
                    "confidence": "medium",
                    "article_id": item["article_id"],
                    "actions": [{"label": "Проверить юнит-экономику", "url": f"/unit-economics?article={item['article_id']}"}],
                }
            )

    cabinet_products = CabinetProduct.objects.filter(cabinet__in=cabinets, is_active=True).select_related("product", "cabinet")
    latest_snapshot_ids = []
    for cabinet_product in cabinet_products:
        snapshot = cabinet_product.snapshots.order_by("-captured_at").first()
        if snapshot:
            latest_snapshot_ids.append(snapshot.id)
            if snapshot.stock is not None and snapshot.stock <= 10:
                attention.append(
                    {
                        "id": f"stock-{cabinet_product.product.external_id}",
                        "severity": "critical" if snapshot.stock <= 3 else "warning",
                        "kind": "stock",
                        "title": f"Остаток SKU {cabinet_product.product.external_id}: {snapshot.stock} шт.",
                        "reason": "Остаток ниже безопасного уровня.",
                        "confidence": "high",
                        "article_id": cabinet_product.product.external_id,
                        "actions": [{"label": "Рассчитать поставку", "url": f"/leftovers?article={cabinet_product.product.external_id}"}],
                    }
                )

    for state in SyncState.objects.filter(cabinet__in=cabinets, status__in=["partial", "error"]):
        attention.append(
            {
                "id": f"sync-{state.id}",
                "severity": "critical" if state.status == "error" else "warning",
                "kind": "sync",
                "title": f"Проблема синхронизации: {state.get_entity_type_display() if hasattr(state, 'get_entity_type_display') else state.entity_type}",
                "reason": state.error_message or "Источник вернул неполные данные.",
                "confidence": "high",
                "actions": [{"label": "Открыть кабинеты", "url": "/tokens"}],
            }
        )

    stored_notifications = Notification.objects.filter(workspace=workspace, status="new")[:10]
    attention.extend(
        {
            "id": f"notification-{item.id}",
            "severity": item.severity,
            "kind": item.kind,
            "title": item.title,
            "reason": item.message,
            "confidence": "high",
            "actions": [{"label": "Открыть", "url": item.action_url}] if item.action_url else [],
        }
        for item in stored_notifications
    )

    quality = "actual" if current_rows else "missing"
    payload = {
        "success": True,
        "filters": {
            "workspace_id": workspace.id,
            "cabinet_id": cabinet_id,
            "article_id": article_id,
            "period_days": period_days,
            "start_date": start_date,
            "end_date": end_date,
        },
        "cabinets": [
            {
                "id": item.id,
                "name": item.name,
                "status": item.status,
                "last_synced_at": item.last_synced_at,
                "products_count": item.cabinet_products.filter(is_active=True).count(),
            }
            for item in cabinets
        ],
        "products": sorted(product_rows.values(), key=lambda item: item["revenue"] if item["revenue"] is not None else Decimal("-1"), reverse=True),
        "kpis": {
            "revenue": _metric(current["revenue"], quality=quality, previous=previous["revenue"], unit="₽"),
            "profit": _metric(current["profit"], quality="estimated" if current["profit"] is not None else "missing", previous=previous["profit"], unit="₽"),
            "margin": _metric(current["margin"], quality="estimated" if current["margin"] is not None else "missing", previous=previous["margin"], unit="%"),
            "drr": _metric(current["drr"], quality=quality, previous=previous["drr"], unit="%"),
            "orders": _metric(current["orders"], quality=quality, previous=previous["orders"]),
            "ad_spend": _metric(current["ad_spend"], quality=quality, previous=previous["ad_spend"], unit="₽"),
        },
        "attention": sorted(attention, key=lambda item: 0 if item["severity"] == "critical" else 1)[:20],
        "chart": [daily[key] for key in sorted(daily)],
        "updated_at": max((item.last_synced_at for item in cabinets if item.last_synced_at), default=None),
        "data_quality": quality,
    }
    return JsonResponse(json_safe(payload))


@api_view(["GET"])
@permission_classes([HasDashboardAccess])
def product_detail_api(request, article_id):
    cabinets = _cabinet_queryset(request.user)
    cabinet_products = list(
        CabinetProduct.objects.filter(
            cabinet__in=cabinets,
            product__external_id=str(article_id),
            is_active=True,
        ).select_related("product", "cabinet")
    )
    stat_rows = list(
        Statics.objects.filter(token_id__in=cabinets.values_list("token_id", flat=True), article_number_WB=str(article_id))
        .order_by("-date")[:90]
    )
    if not cabinet_products and not stat_rows:
        return JsonResponse({"success": False, "error": "Товар не найден", "code": "not_found"}, status=404)

    product = cabinet_products[0].product if cabinet_products else None
    newest_stat = stat_rows[0] if stat_rows else None
    timeline = []
    for row in stat_rows:
        if row.comments:
            timeline.append({"date": row.date, "type": "note", "title": "Комментарий", "details": row.comments})
    workspace_ids = list(cabinets.values_list("workspace_id", flat=True))
    events = AuditEvent.objects.filter(
        workspace_id__in=workspace_ids,
        entity_id=str(article_id),
    )[:40]
    timeline.extend(
        {
            "date": event.created_at,
            "type": event.action,
            "title": event.action.replace("_", " ").capitalize(),
            "details": event.reason,
            "actor": event.actor.get_full_name() or event.actor.username if event.actor else "Система",
        }
        for event in events
    )
    snapshots = ProductSnapshot.objects.filter(cabinet_product__in=cabinet_products).order_by("-captured_at")[:30]
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "product": {
                    "article_id": str(article_id),
                    "name": (product.title if product else "") or (newest_stat.product_name if newest_stat else ""),
                    "vendor_code": newest_stat.article_number_seller if newest_stat else "",
                    "image": newest_stat.img_url if newest_stat else "",
                    "brand": product.brand if product else "",
                    "category": product.category if product else "",
                    "cabinets": [{"id": item.cabinet_id, "name": item.cabinet.name} for item in cabinet_products],
                },
                "snapshots": [
                    {
                        "captured_at": item.captured_at,
                        "price": item.price,
                        "sale_price": item.sale_price,
                        "stock": item.stock,
                        "orders": item.orders,
                        "revenue": item.revenue,
                        "ad_spend": item.ad_spend,
                        "quality": item.data_quality,
                        "source_error": item.source_error,
                    }
                    for item in snapshots
                ],
                "timeline": sorted(timeline, key=lambda item: str(item["date"]), reverse=True)[:50],
                "actions": [
                    {"label": "Воронка", "url": f"/statistics?article={article_id}"},
                    {"label": "SEO", "url": f"/search-seo?article={article_id}"},
                    {"label": "A/B-тест", "url": f"/ab-tests?article={article_id}"},
                    {"label": "Карточка", "url": f"/product-cards?article={article_id}"},
                    {"label": "Репрайсер", "url": f"/repricer?article={article_id}"},
                    {"label": "Автобиддер", "url": f"/autobidder?article={article_id}"},
                ],
            }
        )
    )


@api_view(["GET", "POST"])
@permission_classes([HasDashboardAccess])
def workspace_api(request):
    workspace = get_or_create_personal_workspace(request.user)
    membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    if request.method == "POST":
        if membership.role not in {"owner", "admin"}:
            return JsonResponse({"success": False, "error": "Недостаточно прав", "code": "forbidden"}, status=403)
        if not has_entitlement(request.user, "team_roles"):
            return JsonResponse({"success": False, "error": "Командные роли доступны на тарифе Премиум", "code": "plan_limit"}, status=403)
        data = parse_payload(request)
        email = str(data.get("email") or "").strip().lower()
        role = str(data.get("role") or "viewer")
        valid_roles = {item[0] for item in Membership.ROLE_CHOICES}
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            return JsonResponse({"success": False, "error": "Пользователь должен сначала зарегистрироваться", "code": "not_found"}, status=404)
        if role not in valid_roles or role == "owner":
            return JsonResponse({"success": False, "error": "Недопустимая роль", "code": "validation_error"}, status=400)
        members_limit = plan_limit(request.user, "team_members", default=1)
        existing_members = Membership.objects.filter(workspace=workspace, is_active=True).count()
        already_member = Membership.objects.filter(workspace=workspace, user=user, is_active=True).exists()
        if members_limit is not None and not already_member and existing_members >= members_limit:
            return JsonResponse(
                {
                    "success": False,
                    "error": f"Тариф разрешает не более {members_limit} участников рабочего пространства",
                    "code": "plan_limit",
                },
                status=409,
            )
        Membership.objects.update_or_create(
            workspace=workspace,
            user=user,
            defaults={"role": role, "is_active": True, "invited_by": request.user},
        )
        AuditEvent.objects.create(
            workspace=workspace,
            actor=request.user,
            action="membership_changed",
            entity_type="membership",
            entity_id=str(user.id),
            reason=f"Назначена роль {role}",
        )

    members = Membership.objects.filter(workspace=workspace, is_active=True).select_related("user")
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "workspace": {"id": workspace.id, "name": workspace.name, "role": membership.role},
                "members": [
                    {
                        "id": item.id,
                        "user_id": item.user_id,
                        "name": item.user.get_full_name() or item.user.username,
                        "email": item.user.email,
                        "role": item.role,
                        "role_label": item.get_role_display(),
                    }
                    for item in members
                ],
                "audit": [
                    {
                        "id": event.id,
                        "action": event.action,
                        "entity_type": event.entity_type,
                        "entity_id": event.entity_id,
                        "reason": event.reason,
                        "actor": event.actor.get_full_name() or event.actor.username if event.actor else "Система",
                        "created_at": event.created_at,
                    }
                    for event in AuditEvent.objects.filter(workspace=workspace).select_related("actor")[:50]
                ],
            }
        )
    )


@api_view(["GET", "POST"])
@permission_classes([HasDashboardAccess])
def automation_policies_api(request):
    cabinets = _cabinet_queryset(request.user)
    if request.method == "POST":
        data = parse_payload(request)
        cabinet = cabinets.filter(pk=data.get("cabinet_id")).first()
        automation_type = str(data.get("automation_type") or "")
        valid_types = {item[0] for item in AutomationPolicy.TYPE_CHOICES}
        if not cabinet or automation_type not in valid_types:
            return JsonResponse({"success": False, "error": "Политика не найдена", "code": "not_found"}, status=404)
        feature = {"repricer": "repricer", "autobidder": "autobidder", "auto_reply": "auto_replies"}[automation_type]
        if not has_entitlement(request.user, feature):
            return JsonResponse(
                {"success": False, "error": "Автоматизация недоступна на текущем тарифе", "code": "plan_limit"},
                status=403,
            )
        can_manage = Membership.objects.filter(
            workspace=cabinet.workspace,
            user=request.user,
            is_active=True,
            role__in=("owner", "admin"),
        ).exists()
        if not can_manage:
            return JsonResponse({"success": False, "error": "Недостаточно прав", "code": "forbidden"}, status=403)
        policy, _ = AutomationPolicy.objects.get_or_create(
            workspace=cabinet.workspace,
            cabinet=cabinet,
            automation_type=automation_type,
        )
        requested_kill_switch = bool(data.get("kill_switch", policy.kill_switch))
        if policy.kill_switch and not requested_kill_switch and data.get("confirm_enable") is not True:
            return JsonResponse(
                {"success": False, "error": "Подтвердите включение реальных изменений", "code": "confirmation_required"},
                status=409,
            )
        for field in (
            "dry_run_by_default",
            "min_value",
            "max_value",
            "max_step_percent",
            "max_daily_change_percent",
            "daily_budget",
            "schedule",
            "anomaly_threshold_percent",
            "confirmation_threshold_percent",
            "notification_channels",
        ):
            if field in data:
                setattr(policy, field, data[field])
        policy.kill_switch = requested_kill_switch
        policy.updated_by = request.user
        policy.full_clean()
        policy.save()
        AuditEvent.objects.create(
            workspace=cabinet.workspace,
            actor=request.user,
            action="automation_policy_changed",
            entity_type=automation_type,
            entity_id=str(policy.id),
            reason=str(data.get("reason") or "Политика безопасности обновлена"),
            after={
                "kill_switch": policy.kill_switch,
                "dry_run_by_default": policy.dry_run_by_default,
                "max_step_percent": str(policy.max_step_percent),
                "max_daily_change_percent": str(policy.max_daily_change_percent),
                "daily_budget": str(policy.daily_budget),
                "schedule": policy.schedule,
            },
        )

    policies = AutomationPolicy.objects.filter(cabinet__in=cabinets).select_related("cabinet")
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "policies": [
                    {
                        "id": item.id,
                        "cabinet_id": item.cabinet_id,
                        "cabinet_name": item.cabinet.name,
                        "automation_type": item.automation_type,
                        "automation_type_label": item.get_automation_type_display(),
                        "kill_switch": item.kill_switch,
                        "dry_run_by_default": item.dry_run_by_default,
                        "min_value": item.min_value,
                        "max_value": item.max_value,
                        "max_step_percent": item.max_step_percent,
                        "max_daily_change_percent": item.max_daily_change_percent,
                        "daily_budget": item.daily_budget,
                        "schedule": item.schedule,
                        "anomaly_threshold_percent": item.anomaly_threshold_percent,
                        "confirmation_threshold_percent": item.confirmation_threshold_percent,
                        "notification_channels": item.notification_channels,
                        "updated_at": item.updated_at,
                        "runs": [
                            {
                                "id": run.id,
                                "entity_id": run.entity_id,
                                "before": run.before,
                                "after": run.after,
                                "reason": run.reason,
                                "status": run.status,
                                "status_label": run.get_status_display(),
                                "can_rollback": run.can_rollback,
                                "created_at": run.created_at,
                            }
                            for run in item.runs.all()[:20]
                        ],
                    }
                    for item in policies
                ],
            }
        )
    )
