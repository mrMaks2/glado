from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from accounts.entitlements import has_entitlement
from accounts.identity import user_avatar_initial, user_display_name
from catalog.models import CabinetProduct, MarketplaceCabinet, ProductSnapshot
from catalog.services import normalized_article_ids
from common.frontend_api import (
    HasAlertManagementAccess,
    HasDashboardAccess,
    HasTaskManagementAccess,
    json_safe,
    parse_payload,
)
from statistics_app.models import Statics
from common.wb_api import get_accessible_wb_tokens
from unit_economics.calculations import aggregate_economics
from unit_economics.services import CostResolver, economics_for_stat

from .alerts import (
    MANAGED_OPERATIONAL_ALERT_PREFIXES,
    collect_operational_alert_specs,
    operational_attention_items,
)
from .access import user_has_workspace_capability
from .models import AuditEvent, AutomationPolicy, Membership, Notification, Workspace, WorkspaceInvitation, WorkspaceTask
from .services import (
    ACTIVE_WORKSPACE_SESSION_KEY,
    activate_request_workspace,
    get_or_create_personal_workspace,
    queue_workspace_invitation_email,
    workspace_team_limit,
    workspace_team_usage,
    workspace_switcher_context,
)


User = get_user_model()


def _product_action_url(path, article_id, token_id=None):
    params = {"article": str(article_id)}
    if token_id is not None:
        params["cabinet"] = str(token_id)
    return f"{path}?{urlencode(params)}"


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
    summary = aggregate_economics(economics_for_stat(row, costs) for row in rows)
    revenue = summary["revenue"]
    ad_spend = summary["ad_cost"]
    return {
        **summary, "ad_spend": ad_spend,
        "drr": ad_spend / revenue * 100 if ad_spend is not None and revenue not in (None, 0) else None,
    }


def _costs_for_user(user):
    return CostResolver(get_accessible_wb_tokens(user))


def _cabinet_queryset(user):
    queryset = MarketplaceCabinet.objects.filter(
        workspace__memberships__user=user,
        workspace__memberships__is_active=True,
        is_active=True,
    ).select_related("token", "workspace")
    active_workspace_id = getattr(user, "_glado_active_workspace_id", None)
    if active_workspace_id:
        queryset = queryset.filter(workspace_id=active_workspace_id)
    return queryset


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def workspace_switcher_api(request):
    if request.method == "POST":
        data = parse_payload(request)
        try:
            workspace_id = int(data.get("workspace_id"))
        except (TypeError, ValueError):
            return JsonResponse(
                {"success": False, "error": "Выберите рабочий стол", "code": "validation_error"},
                status=400,
            )

        membership = (
            Membership.objects.filter(
                user=request.user,
                workspace_id=workspace_id,
                workspace__is_active=True,
                is_active=True,
            )
            .select_related("workspace__organization")
            .first()
        )
        if membership is None:
            return JsonResponse(
                {"success": False, "error": "Рабочий стол недоступен", "code": "forbidden"},
                status=403,
            )

        request.session[ACTIVE_WORKSPACE_SESSION_KEY] = membership.workspace_id
        request.user._glado_active_workspace_id = membership.workspace_id
    else:
        activate_request_workspace(request, request.user, create=True)

    return JsonResponse({"success": True, "workspaces": workspace_switcher_context(request, create=True)})


def _serialize_task(task):
    today = timezone.localdate()
    closed = task.status in {"done", "canceled"}
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "status_label": task.get_status_display(),
        "priority": task.priority,
        "priority_label": task.get_priority_display(),
        "assignee_id": task.assignee_id,
        "assignee_name": (
            task.assignee.get_full_name() or task.assignee.username if task.assignee else ""
        ),
        "created_by_id": task.created_by_id,
        "created_by_name": (
            task.created_by.get_full_name() or task.created_by.username if task.created_by else "Система"
        ),
        "due_date": task.due_date,
        "is_overdue": bool(task.due_date and task.due_date < today and not closed),
        "completed_at": task.completed_at,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def _workspace_payload(workspace, membership):
    members = list(
        Membership.objects.filter(workspace=workspace, is_active=True)
        .select_related("user")
        .order_by("created_at")
    )
    tasks = list(
        WorkspaceTask.objects.filter(workspace=workspace)
        .select_related("assignee", "created_by")
        .order_by("status", "due_date", "-updated_at")
    )
    serialized_tasks = [_serialize_task(task) for task in tasks]
    pending_invitations = list(
        WorkspaceInvitation.objects.filter(workspace=workspace, is_active=True, accepted_at__isnull=True)
        .select_related("invited_by")
        .order_by("created_at", "id")
    )
    billing_user = workspace.organization.owner
    team_roles_enabled = has_entitlement(billing_user, "team_roles", own_subscription=True)
    can_manage_team = membership.role in {"owner", "admin"} and team_roles_enabled
    members_limit = workspace_team_limit(workspace)
    stored_alerts = Notification.objects.filter(workspace=workspace).exclude(status="resolved")
    for prefix in MANAGED_OPERATIONAL_ALERT_PREFIXES:
        stored_alerts = stored_alerts.exclude(kind__startswith=prefix)
    stored_alerts = list(stored_alerts.order_by("-created_at")[:30])
    live_alerts = collect_operational_alert_specs(workspace=workspace)
    return json_safe(
        {
            "success": True,
            "workspace": {
                "id": workspace.id,
                "name": workspace.name,
                "role": membership.role,
                "role_label": membership.get_role_display(),
            },
            "permissions": {
                "can_manage_team": can_manage_team,
                "can_create_tasks": membership.role != "viewer",
                "team_roles_enabled": team_roles_enabled,
                "team_members_count": len(members),
                "pending_invitations_count": len(pending_invitations),
                "team_seats_used": len(members) + len(pending_invitations),
                "team_members_limit": members_limit,
            },
            "role_options": [
                {"value": value, "label": label}
                for value, label in Membership.ROLE_CHOICES
                if value != "owner"
            ],
            "members": [
                {
                    "id": item.id,
                    "user_id": item.user_id,
                    "name": user_display_name(item.user),
                    "avatar_initial": user_avatar_initial(item.user),
                    "email": item.user.email,
                    "role": item.role,
                    "role_label": item.get_role_display(),
                    "is_current": item.user_id == membership.user_id,
                    "can_edit": bool(
                        can_manage_team
                        and item.role != "owner"
                        and item.user_id != membership.user_id
                        and (membership.role == "owner" or item.role != "admin")
                    ),
                }
                for item in members
            ],
            "pending_invitations": [
                {
                    "id": item.id,
                    "email": item.email,
                    "role": item.role,
                    "role_label": item.get_role_display(),
                    "invited_at": item.created_at,
                    "invited_by": (
                        item.invited_by.get_full_name() or item.invited_by.username
                        if item.invited_by
                        else "Система"
                    ),
                    "can_edit": bool(
                        can_manage_team and (membership.role == "owner" or item.role != "admin")
                    ),
                }
                for item in pending_invitations
            ],
            "tasks": serialized_tasks,
            "task_counts": {
                "all": len(serialized_tasks),
                "open": sum(task["status"] not in {"done", "canceled"} for task in serialized_tasks),
                "in_progress": sum(task["status"] == "in_progress" for task in serialized_tasks),
                "overdue": sum(task["is_overdue"] for task in serialized_tasks),
                "done": sum(task["status"] == "done" for task in serialized_tasks),
            },
            "alerts": [
                {
                    "id": alert.id,
                    "title": alert.title,
                    "message": alert.message,
                    "severity": alert.severity,
                    "status": alert.status,
                    "action_url": alert.action_url,
                    "created_at": alert.created_at,
                    "can_resolve": True,
                }
                for alert in stored_alerts
            ]
            + [
                {
                    "id": f"operational-{alert['kind']}",
                    "kind": alert["kind"],
                    "title": alert["title"],
                    "message": alert["message"],
                    "severity": alert["severity"],
                    "status": "new",
                    "action_url": alert["action_url"],
                    "created_at": alert.get("metadata", {}).get("last_synced_at"),
                    "can_resolve": False,
                    **alert.get("metadata", {}),
                }
                for alert in live_alerts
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


def _task_assignee(workspace, value):
    if value in (None, "", 0, "0"):
        return None
    membership = (
        Membership.objects.filter(workspace=workspace, user_id=value, is_active=True)
        .select_related("user")
        .first()
    )
    return membership.user if membership else None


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

    cabinets = list(_cabinet_queryset(request.user).select_related(
        "token__user__subscription", "workspace__organization__owner__subscription"
    ).order_by("name"))
    available = {item.pk: set(normalized_article_ids(item.token)) for item in cabinets}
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
    daily_stats = {}
    for row in current_rows:
        daily_stats.setdefault(row.date.isoformat(), []).append(row)
        bucket = daily.setdefault(row.date.isoformat(), {"date": row.date, "revenue": None, "orders": None, "ad_spend": None})
        _add_present(bucket, "revenue", row.total_sum_orders)
        _add_present(bucket, "orders", row.total_num_orders)
        _add_present(bucket, "ad_spend", row.adv_expenses)
    for day, rows in daily_stats.items():
        for target, source in (("revenue", "total_sum_orders"), ("orders", "total_num_orders"), ("ad_spend", "adv_expenses")):
            values = [getattr(row, source) for row in rows]
            daily[day][target] = sum(values) if None not in values else None

    product_rows = {}
    product_stats = {}
    for row in current_rows:
        product_key = (row.token_id, str(row.article_number_WB))
        product_stats.setdefault(product_key, []).append(row)
        item = product_rows.setdefault(
            product_key,
            {
                "article_id": str(row.article_number_WB),
                "token_id": row.token_id,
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
        # Historical total_views contained synthetic zero/openings; no supported source.
        item["views"] = None
        _add_present(item, "clicks", row.total_clicks)
        _add_present(item, "baskets", row.total_basket)

    attention = operational_attention_items(workspace=workspace, cabinets=cabinets)
    for item in product_rows.values():
        economics = _summary(product_stats[(item["token_id"], item["article_id"])], costs)
        item.update(revenue=economics["revenue"], orders=economics["orders"], ad_spend=economics["ad_spend"])
        item["drr"] = item["ad_spend"] / item["revenue"] * 100 if item["ad_spend"] is not None and item["revenue"] else None
        item["ctr"] = item["clicks"] / item["views"] * 100 if item["clicks"] is not None and item["views"] else None
        item["cr"] = item["orders"] / item["baskets"] * 100 if item["orders"] is not None and item["baskets"] else None
        item["profit"] = economics["profit"]
        item["buyouts_sum"] = economics["buyouts_sum"]
        item["order_profit"] = economics["order_profit"]
        item["profit_basis"] = "buyouts"
        item["missing_inputs"] = economics["missing_inputs"]
        if item["drr"] is not None and item["drr"] >= 20:
            attention.append(
                {
                    "id": f"drr-{item['article_id']}",
                    "severity": "warning",
                    "kind": "advertising",
                    "title": f"ДРР {item['drr']:.1f}% у SKU {item['article_id']}",
                    "reason": "Расход рекламы превысил 20% выручки за выбранный период.",
                    "confidence": "high" if economics.get("ad_spend_verified") else "medium",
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

    # Resolve the latest observation in one query even with five full catalogs.
    latest = ProductSnapshot.objects.filter(cabinet_product=OuterRef("cabinet_product_id")).order_by(
        "-captured_at", "-pk"
    )
    observed_at = timezone.now()
    low_stock = ProductSnapshot.objects.filter(
        pk=Subquery(latest.values("pk")[:1]), cabinet_product__cabinet__in=cabinets,
        cabinet_product__is_active=True, stock__lte=10, data_quality="actual",
        captured_at__range=(observed_at - timedelta(hours=48), observed_at),
    ).select_related("cabinet_product__product", "cabinet_product__cabinet")
    for snapshot in low_stock:
        cabinet_product = snapshot.cabinet_product
        if cabinet_product.product.external_id not in available[cabinet_product.cabinet_id]:
            continue
        attention.append(
            {
                "id": f"stock-{cabinet_product.cabinet_id}-{cabinet_product.product.external_id}",
                "severity": "critical" if snapshot.stock <= 3 else "warning",
                "kind": "stock",
                "title": f"Остаток SKU {cabinet_product.product.external_id}: {snapshot.stock} шт.",
                "reason": "Остаток не выше контрольного порога 10 шт. Проверьте спрос и срок поставки: порог сам по себе не доказывает дефицит.",
                "observed_at": snapshot.captured_at,
                "source": "actual_product_snapshot",
                "threshold_units": 10,
                "confidence": "high",
                "article_id": cabinet_product.product.external_id,
                "token_id": cabinet_product.cabinet.token_id,
                "actions": [{"label": "Рассчитать поставку", "url": _product_action_url(
                    "/leftovers", cabinet_product.product.external_id, cabinet_product.cabinet.token_id)}],
            }
        )

    stored_notifications = Notification.objects.filter(workspace=workspace, status="new")
    for prefix in MANAGED_OPERATIONAL_ALERT_PREFIXES:
        stored_notifications = stored_notifications.exclude(kind__startswith=prefix)
    stored_notifications = stored_notifications[:10]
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
        "economics": {"profit_basis": "buyouts", "order_profit": current["order_profit"], "buyouts_sum": current["buyouts_sum"], "missing_inputs": current["missing_inputs"]},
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
                "products_count": len(available[item.pk]),
            }
            for item in cabinets
        ],
        "products": sorted(product_rows.values(), key=lambda item: item["revenue"] if item["revenue"] is not None else Decimal("-1"), reverse=True),
        "kpis": {
            "revenue": _metric(current["revenue"], quality=quality, previous=previous["revenue"], unit="₽"),
            "profit": _metric(current["profit"], quality="estimated" if current["profit"] is not None else "missing", previous=previous["profit"], unit="₽"),
            "margin": _metric(current["margin"], quality="estimated" if current["margin"] is not None else "missing", previous=previous["margin"], unit="%"),
            "drr": _metric(current["drr"], quality=quality if current.get("ad_spend_verified") else "estimated", previous=previous["drr"], unit="%"),
            "orders": _metric(current["orders"], quality=quality, previous=previous["orders"]),
            "ad_spend": _metric(current["ad_spend"], quality=quality if current.get("ad_spend_verified") else "estimated", previous=previous["ad_spend"], unit="₽"),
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
    selected_token = request.GET.get("token_id")
    if selected_token:
        if not str(selected_token).isdigit():
            return JsonResponse({"success": False, "error": "Выберите кабинет"}, status=400)
        cabinets = cabinets.filter(token_id=selected_token)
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
    snapshots = ProductSnapshot.objects.filter(cabinet_product__in=cabinet_products).select_related("cabinet_product__cabinet").order_by("-captured_at")[:30]
    product_token_ids = sorted({item.cabinet.token_id for item in cabinet_products} | {row.token_id for row in stat_rows})
    action_token_id = product_token_ids[0] if len(product_token_ids) == 1 else None
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "scope": {"token_id": selected_token, "ambiguous": len(product_token_ids) > 1,
                          "timeline_audit_scope": "workspace_unattributed"},
                "product": {
                    "article_id": str(article_id),
                    "name": (product.title if product else "") or (newest_stat.product_name if newest_stat else ""),
                    "vendor_code": newest_stat.article_number_seller if newest_stat else "",
                    "image": newest_stat.img_url if newest_stat else "",
                    "brand": product.brand if product else "",
                    "category": product.category if product else "",
                    "cabinets": [
                        {
                            "id": item.cabinet_id,
                            "token_id": item.cabinet.token_id,
                            "name": item.cabinet.name,
                        }
                        for item in cabinet_products
                    ],
                },
                "snapshots": [
                    {
                        "captured_at": item.captured_at,
                        "token_id": item.cabinet_product.cabinet.token_id,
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
                    action
                    for capability, action in (
                        (
                            "sales_funnel",
                            {"label": "Воронка", "url": _product_action_url("/statistics", article_id, action_token_id)},
                        ),
                        (
                            "search_seo",
                            {
                                "label": "SEO",
                                "url": _product_action_url("/search-seo", article_id, action_token_id),
                            },
                        ),
                        (
                            "ab_tests",
                            {
                                "label": "A/B-тест",
                                "url": _product_action_url("/ab-tests", article_id, action_token_id),
                            },
                        ),
                        (
                            "product_cards",
                            {
                                "label": "Карточка",
                                "url": _product_action_url("/product-cards", article_id, action_token_id),
                            },
                        ),
                        (
                            "repricer",
                            {
                                "label": "Репрайсер",
                                "url": _product_action_url("/repricer", article_id, action_token_id),
                            },
                        ),
                        (
                            "autobidder",
                            {
                                "label": "Автобиддер",
                                "url": _product_action_url("/autobidder", article_id, action_token_id),
                            },
                        ),
                    )
                    if user_has_workspace_capability(request.user, capability)
                ],
            }
        )
    )


@api_view(["GET", "POST"])
@permission_classes([HasDashboardAccess])
def workspace_api(request):
    workspace = get_or_create_personal_workspace(request.user)
    membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    result = None
    if request.method == "POST":
        if membership.role not in {"owner", "admin"}:
            return JsonResponse({"success": False, "error": "Недостаточно прав", "code": "forbidden"}, status=403)
        billing_user = workspace.organization.owner
        if not has_entitlement(billing_user, "team_roles", own_subscription=True):
            return JsonResponse({"success": False, "error": "Командные роли доступны начиная с тарифа Базовый", "code": "plan_limit"}, status=403)
        data = parse_payload(request)
        email = str(data.get("email") or "").strip().lower()
        role = str(data.get("role") or "viewer")
        try:
            validate_email(email)
        except ValidationError:
            return JsonResponse({"success": False, "error": "Введите корректный email", "code": "validation_error"}, status=400)
        valid_roles = {item[0] for item in Membership.ROLE_CHOICES}
        if role == "admin" and membership.role != "owner":
            return JsonResponse({"success": False, "error": "Администратора может назначить только владелец", "code": "forbidden"}, status=403)
        if role not in valid_roles or role == "owner":
            return JsonResponse({"success": False, "error": "Недопустимая роль", "code": "validation_error"}, status=400)
        user = (
            User.objects.filter(
                email__iexact=email,
                is_active=True,
                profile__email_verified_at__isnull=False,
            )
            .order_by("id")
            .first()
        )
        with transaction.atomic():
            # Lock one stable parent row so two simultaneous invitations cannot
            # both observe the same free seat.
            locked_workspace = (
                Workspace.objects.select_for_update()
                .select_related("organization__owner")
                .get(pk=workspace.pk)
            )
            target_membership = Membership.objects.filter(
                workspace=locked_workspace,
                user=user,
            ).first()
            if target_membership and target_membership.role == "owner":
                return JsonResponse(
                    {
                        "success": False,
                        "error": "Роль владельца нельзя изменить",
                        "code": "forbidden",
                    },
                    status=403,
                )
            existing_invitation = WorkspaceInvitation.objects.filter(
                workspace=locked_workspace,
                email__iexact=email,
                is_active=True,
                accepted_at__isnull=True,
            ).first()
            already_member = bool(target_membership and target_membership.is_active)
            usage = workspace_team_usage(locked_workspace)
            if not already_member and not existing_invitation and usage["used"] >= usage["limit"]:
                return JsonResponse(
                    {
                        "success": False,
                        "error": (
                            f"Достигнут лимит команды: {usage['limit']} участников "
                            "включая владельца и ожидающие приглашения"
                        ),
                        "code": "team_members_limit",
                        "team_seats_used": usage["used"],
                        "team_members_limit": usage["limit"],
                    },
                    status=409,
                )
            if user:
                target_membership, created = Membership.objects.update_or_create(
                    workspace=locked_workspace,
                    user=user,
                    defaults={"role": role, "is_active": True, "invited_by": request.user},
                )
                WorkspaceInvitation.objects.filter(
                    workspace=locked_workspace,
                    email__iexact=email,
                    is_active=True,
                ).update(is_active=False, accepted_by=user, accepted_at=timezone.now())
                action = "membership_added" if created else "membership_changed"
                reason = f"Для {email} назначена роль {target_membership.get_role_display()}"
                entity_type = "membership"
                entity_id = str(target_membership.id)
                result = {
                    "status": "member",
                    "email": email,
                    "message": "Пользователь добавлен в рабочее пространство, роль сохранена.",
                }
            else:
                invitation, created = WorkspaceInvitation.objects.update_or_create(
                    workspace=locked_workspace,
                    email=email,
                    defaults={
                        "role": role,
                        "is_active": True,
                        "invited_by": request.user,
                        "accepted_by": None,
                        "accepted_at": None,
                    },
                )
                action = "invitation_created" if created else "invitation_changed"
                reason = f"Для {email} подготовлено приглашение с ролью {invitation.get_role_display()}"
                entity_type = "workspace_invitation"
                entity_id = str(invitation.id)
                result = {
                    "status": "pending",
                    "email": email,
                    "email_queued": True,
                    "message": (
                        "Приглашение отправлено. После регистрации и подтверждения этого "
                        "email сотрудник автоматически получит доступ к кабинету."
                    ),
                }
                queue_workspace_invitation_email(invitation)
            AuditEvent.objects.create(
                workspace=workspace,
                actor=request.user,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                reason=reason,
            )
    payload = _workspace_payload(workspace, membership)
    if result:
        payload["invitation_result"] = result
        payload["message"] = result["message"]
    return JsonResponse(payload)


@api_view(["PATCH", "DELETE"])
@permission_classes([HasDashboardAccess])
def workspace_member_detail_api(request, membership_id):
    workspace = get_or_create_personal_workspace(request.user)
    actor_membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    if actor_membership.role not in {"owner", "admin"}:
        return JsonResponse({"success": False, "error": "Недостаточно прав", "code": "forbidden"}, status=403)
    if not has_entitlement(workspace.organization.owner, "team_roles", own_subscription=True):
        return JsonResponse({"success": False, "error": "Командные роли доступны начиная с тарифа Базовый", "code": "plan_limit"}, status=403)
    target = Membership.objects.filter(pk=membership_id, workspace=workspace, is_active=True).select_related("user").first()
    if not target:
        return JsonResponse({"success": False, "error": "Участник не найден", "code": "not_found"}, status=404)
    if target.role == "owner" or target.user_id == request.user.id:
        return JsonResponse({"success": False, "error": "Нельзя изменить владельца или собственный доступ", "code": "forbidden"}, status=403)
    if actor_membership.role != "owner" and target.role == "admin":
        return JsonResponse({"success": False, "error": "Администратора может изменить только владелец", "code": "forbidden"}, status=403)

    if request.method == "DELETE":
        target.is_active = False
        target.save(update_fields=["is_active", "updated_at"])
        action = "membership_removed"
        reason = f"Участник {target.user.email or target.user.username} удалён из команды"
    else:
        data = parse_payload(request)
        role = str(data.get("role") or "")
        valid_roles = {item[0] for item in Membership.ROLE_CHOICES if item[0] != "owner"}
        if role not in valid_roles:
            return JsonResponse({"success": False, "error": "Недопустимая роль", "code": "validation_error"}, status=400)
        if role == "admin" and actor_membership.role != "owner":
            return JsonResponse({"success": False, "error": "Администратора может назначить только владелец", "code": "forbidden"}, status=403)
        target.role = role
        target.save(update_fields=["role", "updated_at"])
        action = "membership_changed"
        reason = f"Для {target.user.email or target.user.username} назначена роль {target.get_role_display()}"
    AuditEvent.objects.create(
        workspace=workspace,
        actor=request.user,
        action=action,
        entity_type="membership",
        entity_id=str(target.id),
        reason=reason,
    )
    return JsonResponse(_workspace_payload(workspace, actor_membership))


@api_view(["PATCH", "DELETE"])
@permission_classes([HasDashboardAccess])
def workspace_invitation_detail_api(request, invitation_id):
    workspace = get_or_create_personal_workspace(request.user)
    actor_membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    if actor_membership.role not in {"owner", "admin"}:
        return JsonResponse({"success": False, "error": "Недостаточно прав", "code": "forbidden"}, status=403)
    if not has_entitlement(workspace.organization.owner, "team_roles", own_subscription=True):
        return JsonResponse({"success": False, "error": "Командные роли доступны начиная с тарифа Базовый", "code": "plan_limit"}, status=403)
    invitation = WorkspaceInvitation.objects.filter(
        pk=invitation_id,
        workspace=workspace,
        is_active=True,
        accepted_at__isnull=True,
    ).first()
    if not invitation:
        return JsonResponse({"success": False, "error": "Ожидающее приглашение не найдено", "code": "not_found"}, status=404)
    if actor_membership.role != "owner" and invitation.role == "admin":
        return JsonResponse({"success": False, "error": "Приглашение администратора может изменить только владелец", "code": "forbidden"}, status=403)

    if request.method == "DELETE":
        invitation.is_active = False
        invitation.save(update_fields=["is_active", "updated_at"])
        action = "invitation_cancelled"
        reason = f"Приглашение для {invitation.email} отменено"
    else:
        data = parse_payload(request)
        role = str(data.get("role") or "")
        valid_roles = {value for value, _label in Membership.ROLE_CHOICES if value != "owner"}
        if role not in valid_roles:
            return JsonResponse({"success": False, "error": "Недопустимая роль", "code": "validation_error"}, status=400)
        if role == "admin" and actor_membership.role != "owner":
            return JsonResponse({"success": False, "error": "Администратора может назначить только владелец", "code": "forbidden"}, status=403)
        invitation.role = role
        invitation.save(update_fields=["role", "updated_at"])
        queue_workspace_invitation_email(invitation)
        action = "invitation_changed"
        reason = f"Для приглашения {invitation.email} назначена роль {invitation.get_role_display()}"

    AuditEvent.objects.create(
        workspace=workspace,
        actor=request.user,
        action=action,
        entity_type="workspace_invitation",
        entity_id=str(invitation.id),
        reason=reason,
    )
    return JsonResponse(_workspace_payload(workspace, actor_membership))


@api_view(["POST"])
@permission_classes([HasDashboardAccess, HasTaskManagementAccess])
def workspace_tasks_api(request):
    workspace = get_or_create_personal_workspace(request.user)
    membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    if membership.role == "viewer":
        return JsonResponse({"success": False, "error": "Роль «Только просмотр» не может создавать задачи", "code": "forbidden"}, status=403)
    data = parse_payload(request)
    title = str(data.get("title") or "").strip()
    description = str(data.get("description") or "").strip()
    priority = str(data.get("priority") or "normal")
    due_date_raw = str(data.get("due_date") or "").strip()
    assignee_value = data.get("assignee_id")
    if not title:
        return JsonResponse({"success": False, "error": "Укажите название задачи", "code": "validation_error"}, status=400)
    if len(title) > 200 or len(description) > 3000:
        return JsonResponse({"success": False, "error": "Название или описание слишком длинное", "code": "validation_error"}, status=400)
    if priority not in {item[0] for item in WorkspaceTask.PRIORITY_CHOICES}:
        return JsonResponse({"success": False, "error": "Недопустимый приоритет", "code": "validation_error"}, status=400)
    due_date = parse_date(due_date_raw) if due_date_raw else None
    if due_date_raw and not due_date:
        return JsonResponse({"success": False, "error": "Укажите корректный срок", "code": "validation_error"}, status=400)
    assignee = _task_assignee(workspace, assignee_value)
    if assignee_value not in (None, "", 0, "0") and not assignee:
        return JsonResponse({"success": False, "error": "Ответственный не входит в команду", "code": "validation_error"}, status=400)

    task = WorkspaceTask.objects.create(
        workspace=workspace,
        title=title,
        description=description,
        priority=priority,
        assignee=assignee,
        created_by=request.user,
        due_date=due_date,
    )
    AuditEvent.objects.create(
        workspace=workspace,
        actor=request.user,
        action="task_created",
        entity_type="workspace_task",
        entity_id=str(task.id),
        reason=f"Создана задача «{task.title}»",
        after=json_safe(_serialize_task(task)),
    )
    return JsonResponse({"success": True, "task": json_safe(_serialize_task(task))}, status=201)


@api_view(["PATCH", "DELETE"])
@permission_classes([HasDashboardAccess, HasTaskManagementAccess])
def workspace_task_detail_api(request, task_id):
    workspace = get_or_create_personal_workspace(request.user)
    membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    task = WorkspaceTask.objects.filter(pk=task_id, workspace=workspace).select_related("assignee", "created_by").first()
    if not task:
        return JsonResponse({"success": False, "error": "Задача не найдена", "code": "not_found"}, status=404)
    can_edit = membership.role != "viewer" and (
        membership.role in {"owner", "admin"}
        or task.assignee_id == request.user.id
        or task.created_by_id == request.user.id
    )
    if not can_edit:
        return JsonResponse({"success": False, "error": "Недостаточно прав для изменения задачи", "code": "forbidden"}, status=403)

    before = _serialize_task(task)
    if request.method == "DELETE":
        if membership.role not in {"owner", "admin"} and task.created_by_id != request.user.id:
            return JsonResponse({"success": False, "error": "Удалить задачу может автор или администратор", "code": "forbidden"}, status=403)
        title = task.title
        task.delete()
        AuditEvent.objects.create(
            workspace=workspace,
            actor=request.user,
            action="task_deleted",
            entity_type="workspace_task",
            entity_id=str(task_id),
            reason=f"Удалена задача «{title}»",
            before=json_safe(before),
        )
        return JsonResponse({"success": True})

    data = parse_payload(request)
    valid_statuses = {item[0] for item in WorkspaceTask.STATUS_CHOICES}
    valid_priorities = {item[0] for item in WorkspaceTask.PRIORITY_CHOICES}
    if "title" in data:
        title = str(data.get("title") or "").strip()
        if not title or len(title) > 200:
            return JsonResponse({"success": False, "error": "Укажите корректное название задачи", "code": "validation_error"}, status=400)
        task.title = title
    if "description" in data:
        description = str(data.get("description") or "").strip()
        if len(description) > 3000:
            return JsonResponse({"success": False, "error": "Описание слишком длинное", "code": "validation_error"}, status=400)
        task.description = description
    if "priority" in data:
        priority = str(data.get("priority") or "")
        if priority not in valid_priorities:
            return JsonResponse({"success": False, "error": "Недопустимый приоритет", "code": "validation_error"}, status=400)
        task.priority = priority
    if "status" in data:
        status = str(data.get("status") or "")
        if status not in valid_statuses:
            return JsonResponse({"success": False, "error": "Недопустимый статус", "code": "validation_error"}, status=400)
        task.status = status
        task.completed_at = timezone.now() if status == "done" else None
    if "due_date" in data:
        due_date_raw = str(data.get("due_date") or "").strip()
        due_date = parse_date(due_date_raw) if due_date_raw else None
        if due_date_raw and not due_date:
            return JsonResponse({"success": False, "error": "Укажите корректный срок", "code": "validation_error"}, status=400)
        task.due_date = due_date
    if "assignee_id" in data:
        assignee_value = data.get("assignee_id")
        assignee = _task_assignee(workspace, assignee_value)
        if assignee_value not in (None, "", 0, "0") and not assignee:
            return JsonResponse({"success": False, "error": "Ответственный не входит в команду", "code": "validation_error"}, status=400)
        task.assignee = assignee
    task.save()
    task.refresh_from_db()
    task = WorkspaceTask.objects.select_related("assignee", "created_by").get(pk=task.pk)
    after = _serialize_task(task)
    AuditEvent.objects.create(
        workspace=workspace,
        actor=request.user,
        action="task_changed",
        entity_type="workspace_task",
        entity_id=str(task.id),
        reason=f"Обновлена задача «{task.title}»",
        before=json_safe(before),
        after=json_safe(after),
    )
    return JsonResponse({"success": True, "task": json_safe(after)})


@api_view(["PATCH"])
@permission_classes([HasDashboardAccess, HasAlertManagementAccess])
def workspace_alert_detail_api(request, notification_id):
    workspace = get_or_create_personal_workspace(request.user)
    membership = Membership.objects.get(workspace=workspace, user=request.user, is_active=True)
    if membership.role == "viewer":
        return JsonResponse({"success": False, "error": "Роль «Только просмотр» не может закрывать уведомления", "code": "forbidden"}, status=403)
    alert = Notification.objects.filter(pk=notification_id, workspace=workspace).first()
    if not alert:
        return JsonResponse({"success": False, "error": "Уведомление не найдено", "code": "not_found"}, status=404)
    status = str(parse_payload(request).get("status") or "")
    if status not in {"read", "resolved"}:
        return JsonResponse({"success": False, "error": "Недопустимый статус", "code": "validation_error"}, status=400)
    now = timezone.now()
    alert.status = status
    alert.read_at = alert.read_at or now
    alert.resolved_at = now if status == "resolved" else None
    alert.save(update_fields=["status", "read_at", "resolved_at"])
    if status == "resolved":
        AuditEvent.objects.create(
            workspace=workspace,
            actor=request.user,
            action="alert_resolved",
            entity_type="notification",
            entity_id=str(alert.id),
            reason=alert.title,
        )
    return JsonResponse(_workspace_payload(workspace, membership))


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
