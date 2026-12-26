from common.wb_transport import wb_access
from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.http import JsonResponse
from celery.result import AsyncResult
from kombu.exceptions import OperationalError
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasAutobidderAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_accessible_wb_tokens, get_user_wb_token
from workspaces.automation import (
    AutomationBlocked,
    ensure_automation_allowed,
    policy_for_token,
    record_automation_run,
)
from workspaces.models import AutomationRun
from workspaces.services import ensure_token_role

from .models import AutoBidderRule
from .services import (
    AutobidderSafetyError,
    ensure_rule_budget_available,
    fetch_available_campaigns,
    get_or_create_autobidder_rule,
    latest_autobidder_logs,
    pause_campaigns_for_budget,
    run_autobidder_rule,
    serialize_autobidder_rule,
    update_autobidder_rule,
)
from .tasks import _autobidder_entity_id, execute_autobidder_rollback, reconcile_autobidder_runs


@api_view(["GET"])
@permission_classes([HasAutobidderAccess])
def autobidder_campaigns_api(request):
    try:
        token = get_user_wb_token(request.user, request.GET.get("token_id"))
        ensure_token_role(request.user, token, "autobidder")
        campaigns = fetch_available_campaigns(token)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    except WBAPIError as exc:
        return JsonResponse(
            {"success": False, "error": str(exc), "code": "campaigns_unavailable"},
            status=502,
        )
    return JsonResponse(json_safe({"success": True, "campaigns": campaigns}))


@api_view(["GET", "POST"])
@permission_classes([HasAutobidderAccess])
def autobidder_rules_api(request):
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                token = get_user_wb_token(request.user, token_id)
                rule = get_or_create_autobidder_rule(request.user, token)
                rules = [serialize_autobidder_rule(rule)]
            except (ValidationError, ValueError) as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [
                serialize_autobidder_rule(rule)
                for rule in AutoBidderRule.objects.select_related("token").filter(token__in=get_accessible_wb_tokens(request.user)).order_by("token__token_name", "name")
            ]
        return JsonResponse(json_safe({"success": True, "rules": rules, "logs": latest_autobidder_logs(request.user)}))

    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "autobidder")
        rule = get_or_create_autobidder_rule(request.user, token)
        rule = update_autobidder_rule(rule, data)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_autobidder_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasAutobidderAccess])
def autobidder_run_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "autobidder")
        dry_run_value = data.get("dry_run", True)
        dry_run = dry_run_value if isinstance(dry_run_value, bool) else str(dry_run_value).lower() not in {"0", "false", "no", "off"}
        if not dry_run and not wb_access(effect="bid"):
            return JsonResponse({"success": False, "error": "Запись в WB отключена", "code": "write_disabled"}, status=403)
        if "draft" in data:
            if not dry_run or not isinstance(data["draft"],dict):
                raise ValueError("Черновик доступен только для проверки")
            rule = AutoBidderRule.objects.filter(user=token.user, token=token, name="Автобиддер WB").first()
            if rule is None:
                raise ValueError("Сначала откройте настройки кабинета")
            update_autobidder_rule(rule, data["draft"], persist=False)
            result = run_autobidder_rule(rule, dry_run=True)
            return JsonResponse(json_safe({"success": True, **result, "rule": serialize_autobidder_rule(rule)}))
        rule = get_or_create_autobidder_rule(request.user, token)
        policy = policy_for_token(token, "autobidder", actor=request.user)
        preview = run_autobidder_rule(rule, dry_run=True)
        entity_changes = [
            {
                "entity_id": _autobidder_entity_id(item),
                "percent": abs(item["new_bid"] - item["old_bid"]) / item["old_bid"] * 100,
            }
            for item in preview.get("decisions", [])
            if item.get("old_bid") and item.get("actionable") is not False
        ]
        if not dry_run:
            ensure_rule_budget_available(rule, preview)
        ensure_automation_allowed(
            policy,
            dry_run=dry_run,
            confirmed=data.get("confirmed") is True,
            change_percent=max((item["percent"] for item in entity_changes), default=0),
            entity_changes=entity_changes,
            target_values=[
                item.get("new_bid")
                for item in preview.get("decisions", [])
                if item.get("actionable") is not False
            ],
            projected_budget=(preview.get("budget") or {}).get("spent"),
        )
        result = preview if dry_run else run_autobidder_rule(rule, dry_run=False, prepared=preview)
        applied = not dry_run and result.get("status") == "applied"
        pending = not dry_run and result.get("status") == "processing"
        automation_runs = []
        pending_run_ids = []
        for item in result.get("decisions", []):
            item_applied = applied and item.get("actionable") is not False
            item_pending = pending and item.get("actionable") is not False
            automation_run = record_automation_run(
                policy,
                actor=request.user,
                entity_id=_autobidder_entity_id(item),
                before={
                    "bid": item.get("old_bid"),
                    "campaign_id": item.get("campaign_id"),
                    "article_id": item.get("article_id"),
                    "placement": item.get("placement"),
                },
                after={
                    "bid": item.get("new_bid"),
                    "campaign_id": item.get("campaign_id"),
                    "article_id": item.get("article_id"),
                    "placement": item.get("placement"),
                },
                reason=item.get("decision", ""),
                status=(
                    "blocked"
                    if item.get("actionable") is False
                    else "preview"
                    if dry_run
                    else "pending"
                    if item_pending
                    else "applied"
                    if item_applied
                    else "error"
                ),
                request_id=getattr(request, "request_id", ""),
                can_rollback=item_applied,
            )
            automation_runs.append(automation_run.id)
            if item_pending:
                pending_run_ids.append(automation_run.id)
        if pending_run_ids:
            reconcile_autobidder_runs.apply_async(
                args=[rule.id, pending_run_ids],
                kwargs={"snapshot_key": result.get("snapshot_key") or ""},
                countdown=35,
                queue="automation",
            )
    except AutomationBlocked as exc:
        if exc.code == "daily_budget_exceeded" and "rule" in locals() and not locals().get("dry_run", True):
            try:
                pause_campaigns_for_budget(rule, preview.get("active_campaign_ids"))
            except (AutobidderSafetyError, WBAPIError):
                pass
        if "policy" in locals():
            record_automation_run(
                policy,
                actor=request.user,
                reason=str(exc),
                status="confirmation_required" if exc.code == "confirmation_required" else "blocked",
                request_id=getattr(request, "request_id", ""),
            )
        return JsonResponse({"success": False, "error": str(exc), "code": exc.code}, status=409)
    except AutobidderSafetyError as exc:
        if "policy" in locals():
            record_automation_run(
                policy,
                actor=request.user,
                reason=str(exc),
                status="blocked",
                request_id=getattr(request, "request_id", ""),
            )
        return JsonResponse({"success": False, "error": str(exc), "code": exc.code}, status=409)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, **result, "automation_run_ids": automation_runs, "rule": serialize_autobidder_rule(rule), "logs": latest_autobidder_logs(request.user)}))


@api_view(["POST"])
@permission_classes([HasAutobidderAccess])
def autobidder_rollback_api(request, run_id):
    data = parse_payload(request)
    if data.get("confirmed") is not True:
        return JsonResponse(
            {"success": False, "error": "Подтвердите откат ставки", "code": "confirmation_required"},
            status=409,
        )
    run_exists = AutomationRun.objects.filter(
        pk=run_id,
        policy__automation_type="autobidder",
        policy__workspace__memberships__user=request.user,
        policy__workspace__memberships__is_active=True,
        policy__workspace__memberships__role__in=("owner", "admin", "ads_manager"),
    ).exists()
    if not run_exists:
        return JsonResponse({"success": False, "error": "Запуск не найден", "code": "not_found"}, status=404)
    try:
        task = execute_autobidder_rollback.apply_async(
            args=[run_id, request.user.id],
            kwargs={"request_id": getattr(request, "request_id", "")},
            queue="automation",
        )
        cache.set(f"autobidder-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse({"success": False, "error": "Очередь отката временно недоступна", "code": "queue_unavailable"}, status=503)
    return JsonResponse({"success": True, "task_id": task.id, "status": "pending"}, status=202)


@api_view(["GET"])
@permission_classes([HasAutobidderAccess])
def autobidder_task_api(request, task_id):
    if cache.get(f"autobidder-task-owner:{task_id}") != request.user.id:
        return JsonResponse({"success": False, "error": "Задача не найдена", "code": "not_found"}, status=404)
    task = AsyncResult(task_id)
    if task.state == "SUCCESS":
        return JsonResponse(json_safe({"task_status": "success", **(task.result or {})}))
    if task.state == "FAILURE":
        return JsonResponse({"success": False, "task_status": "failure", "error": "Откат завершился с ошибкой", "code": "rollback_failed"}, status=502)
    return JsonResponse({"success": True, "task_status": "pending", "progress": "Проверяем журнал и возвращаем ставку"})
