from accounts.usage import public_data_authorized, usage_summary
from workspaces.access import workspace_billing_user
from common.wb_transport import wb_access
from django.http import JsonResponse
from django.core.cache import cache
from django.core.exceptions import ValidationError
from celery.result import AsyncResult
from kombu.exceptions import OperationalError
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasRepricerAccess, IsSuperuser, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token
from common.wb_transport import MANUAL_STOREFRONT_QUEUE, manual_storefront_enabled, seller_page_url
from workspaces.models import AutomationRun
from workspaces.services import ensure_token_role
from .models import RepricerRule
from .services import (
    get_or_create_repricer_rule,
    latest_repricer_logs,
    serialize_repricer_rule,
    update_repricer_rule,
)
from .tasks import execute_repricer_rollback, execute_repricer_run, run_wb_dom_diagnostic


@api_view(["POST"])
@permission_classes([IsSuperuser])
def wb_dom_diagnostic_run_api(request):
    try:
        data = parse_payload(request)
        token_id = data.get("token_id")
        seller_id = str(data.get("seller_id") or "").strip()
        has_token = token_id not in (None, "")
        if has_token == bool(seller_id):
            raise ValueError("Укажите либо WB-токен, либо ID кабинета")
        target = seller_page_url(seller_id) if seller_id else None
        queue = "automation"
        task_kwargs = {"request_id": getattr(request, "request_id", "")}
        if has_token:
            token = get_user_wb_token(request.user, token_id)
            task_kwargs["token_id"] = token.id
        else:
            if not public_data_authorized():
                return JsonResponse({"success": False, "code": "source_disabled",
                    "error": "Витрина отключена. Для проверки цен через API выберите кабинет."}, status=409)
            task_kwargs["seller_id"] = seller_id
            if manual_storefront_enabled():
                task_kwargs["public_url"] = target
                queue = MANUAL_STOREFRONT_QUEUE
        task = run_wb_dom_diagnostic.apply_async(
            args=[request.user.id],
            kwargs=task_kwargs,
            queue=queue, expires=300,
        )
        cache.set(f"wb-dom-diagnostic-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse(
            {"success": False, "error": "Очередь проверки витрины временно недоступна", "code": "queue_unavailable"},
            status=503,
        )
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc), "code": "invalid_cabinet"}, status=400)
    return JsonResponse({"success": True, "task_id": task.id, "task_status": "pending"}, status=202)


@api_view(["GET"])
@permission_classes([IsSuperuser])
def wb_dom_diagnostic_task_api(request, task_id):
    if cache.get(f"wb-dom-diagnostic-owner:{task_id}") != request.user.id:
        return JsonResponse({"success": False, "error": "Проверка не найдена", "code": "not_found"}, status=404)
    task = AsyncResult(task_id)
    if task.state == "SUCCESS":
        return JsonResponse(json_safe({"success": True, "task_status": "success", "report": task.result or {}}))
    if task.state == "FAILURE":
        return JsonResponse(
            {
                "success": False,
                "task_status": "failure",
                "error": str(task.result or "Проверка витрины завершилась с ошибкой")[:2000],
                "code": "parser_diagnostic_failed",
            },
            status=502,
        )
    return JsonResponse(
        {
            "success": True,
            "task_status": "pending",
            "celery_state": task.state.lower(),
            "progress": "Проверяем доступность источника и цены",
        }
    )


@api_view(["GET", "POST"])
@permission_classes([HasRepricerAccess])
def repricer_rules_api(request):
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                token = get_user_wb_token(request.user, token_id)
                rule = get_or_create_repricer_rule(request.user, token, sync=False)
                rules = [serialize_repricer_rule(rule)]
            except (ValidationError, ValueError) as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [
                serialize_repricer_rule(rule)
                for rule in RepricerRule.objects.select_related("token").filter(token__in=get_accessible_wb_tokens(request.user)).order_by("token__token_name", "name")
            ]
        return JsonResponse(json_safe({"success": True, "remaining": (usage_summary(workspace_billing_user(request.user)) or {}).get("remaining"), "storefront_enabled": public_data_authorized(), "rules": rules, "logs": latest_repricer_logs(request.user, token=token if token_id else None)}))

    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "repricer")
        rule = get_or_create_repricer_rule(request.user, token)
        rule = update_repricer_rule(rule, data)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse(json_safe({"success": True, "rule": serialize_repricer_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasRepricerAccess])
def repricer_run_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "repricer")
        if "draft" in data:
            if data.get("dry_run") is not True or not isinstance(data["draft"], dict):
                raise ValidationError("Черновик доступен только для проверки")
            rule = RepricerRule.objects.filter(token=token, user=token.user).first()
            if not rule:
                raise ValidationError("Откройте настройки кабинета")
        else:
            rule = get_or_create_repricer_rule(request.user, token)
        if not data.get("dry_run", True) and not wb_access(effect="price"):
            return JsonResponse({"success": False, "error": "Запись в WB отключена", "code": "write_disabled"}, status=403)
        task = execute_repricer_run.apply_async(
            args=[rule.id, request.user.id],
            kwargs={
                "dry_run": bool(data.get("dry_run", True)),
                "confirmed": data.get("confirmed") is True,
                **({"draft": data["draft"]} if "draft" in data else {}),
                "preview_id": str(data.get("preview_id") or "")[:32],
                "request_id": getattr(request, "request_id", ""),
            },
            queue="automation", expires=300,
        )
        cache.set(f"repricer-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse({"success": False, "error": "Очередь проверки витрины временно недоступна", "code": "queue_unavailable"}, status=503)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse({"success": True, "task_id": task.id, "status": "pending", "source_priority": ["wb_prices_api"] + (["wb_dom"] if public_data_authorized() and rule.article_rules.filter(is_enabled=True, strategy__in=("wallet", "competitors")).exists() else [])}, status=202)


@api_view(["GET"])
@permission_classes([HasRepricerAccess])
def repricer_task_api(request, task_id):
    if cache.get(f"repricer-task-owner:{task_id}") != request.user.id:
        return JsonResponse({"success": False, "error": "Задача не найдена", "code": "not_found"}, status=404)
    task = AsyncResult(task_id)
    if task.state == "SUCCESS":
        return JsonResponse(json_safe({"task_status": "success", **(task.result or {})}))
    if task.state == "FAILURE":
        return JsonResponse({"success": False, "task_status": "failure", "error": "Проверка витрины завершилась с ошибкой", "code": "parser_failed"}, status=502)
    return JsonResponse({"success": True, "task_status": "pending", "progress": "Проверяем цены продавца и доступность источников WB"})


@api_view(["POST"])
@permission_classes([HasRepricerAccess])
def repricer_rollback_api(request, run_id):
    data = parse_payload(request)
    if data.get("confirmed") is not True:
        return JsonResponse(
            {"success": False, "error": "Подтвердите откат цены", "code": "confirmation_required"},
            status=409,
        )
    if not wb_access(effect="price_rollback"):
        return JsonResponse({"success": False, "error": "Запись в WB отключена", "code": "write_disabled"}, status=403)
    run_exists = AutomationRun.objects.filter(
        pk=run_id,
        policy__automation_type="repricer",
        policy__workspace__memberships__user=request.user,
        policy__workspace__memberships__is_active=True,
        policy__workspace__memberships__role__in=("owner", "admin", "price_manager"),
    ).exists()
    if not run_exists:
        return JsonResponse({"success": False, "error": "Запуск не найден", "code": "not_found"}, status=404)
    try:
        task = execute_repricer_rollback.apply_async(
            args=[run_id, request.user.id],
            kwargs={"request_id": getattr(request, "request_id", "")},
            queue="automation", expires=300,
        )
        cache.set(f"repricer-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse({"success": False, "error": "Очередь отката временно недоступна", "code": "queue_unavailable"}, status=503)
    return JsonResponse({"success": True, "task_id": task.id, "status": "pending"}, status=202)
