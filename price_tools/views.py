import re

from django.http import JsonResponse
from django.core.cache import cache
from django.core.exceptions import ValidationError
from celery.result import AsyncResult
from kombu.exceptions import OperationalError
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasRepricerAccess, IsSuperuser, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token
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


def _diagnostic_targets(data):
    seller_id = str(data.get("seller_id") or "").strip()
    if seller_id and not seller_id.isdigit():
        raise ValueError("ID продавца должен содержать только цифры")
    if len(seller_id) > 30:
        raise ValueError("ID продавца слишком длинный")

    raw_articles = data.get("article_ids") or []
    if isinstance(raw_articles, str):
        raw_articles = re.split(r"[\s,;]+", raw_articles)
    elif not isinstance(raw_articles, (list, tuple, set)):
        raw_articles = [raw_articles]
    article_ids = list(dict.fromkeys(str(value).strip() for value in raw_articles if str(value).strip()))
    if any(not article.isdigit() for article in article_ids):
        raise ValueError("Артикулы должны содержать только цифры")
    if any(len(article) > 30 for article in article_ids):
        raise ValueError("Артикул слишком длинный")
    if len(article_ids) > 10:
        raise ValueError("За одну проверку можно указать не более 10 артикулов")
    if not seller_id and not article_ids:
        raise ValueError("Укажите ID продавца или хотя бы один артикул")
    return seller_id, article_ids


@api_view(["POST"])
@permission_classes([IsSuperuser])
def wb_dom_diagnostic_run_api(request):
    try:
        seller_id, article_ids = _diagnostic_targets(parse_payload(request))
        task = run_wb_dom_diagnostic.apply_async(
            args=[request.user.id],
            kwargs={
                "seller_id": seller_id,
                "article_ids": article_ids,
                "request_id": getattr(request, "request_id", ""),
            },
            queue="browser",
        )
        cache.set(f"wb-dom-diagnostic-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse(
            {"success": False, "error": "Очередь DOM-парсера временно недоступна", "code": "queue_unavailable"},
            status=503,
        )
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc), "code": "invalid_targets"}, status=400)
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
                "error": str(task.result or "DOM-парсер завершился с ошибкой")[:2000],
                "code": "parser_diagnostic_failed",
            },
            status=502,
        )
    return JsonResponse(
        {
            "success": True,
            "task_status": "pending",
            "celery_state": task.state.lower(),
            "progress": "Запускаем Chromium и проверяем DOM Wildberries",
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
                rule = get_or_create_repricer_rule(request.user, token)
                rules = [serialize_repricer_rule(rule)]
            except (ValidationError, ValueError) as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [
                serialize_repricer_rule(rule)
                for rule in RepricerRule.objects.select_related("token").filter(token__in=get_accessible_wb_tokens(request.user)).order_by("token__token_name", "name")
            ]
        return JsonResponse(json_safe({"success": True, "rules": rules, "logs": latest_repricer_logs(request.user)}))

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
        rule = get_or_create_repricer_rule(request.user, token)
        task = execute_repricer_run.apply_async(
            args=[rule.id, request.user.id],
            kwargs={
                "dry_run": bool(data.get("dry_run", True)),
                "confirmed": data.get("confirmed") is True,
                "request_id": getattr(request, "request_id", ""),
            },
            queue="browser",
        )
        cache.set(f"repricer-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse({"success": False, "error": "Очередь DOM-парсера временно недоступна", "code": "queue_unavailable"}, status=503)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse({"success": True, "task_id": task.id, "status": "pending", "source_priority": ["wb_dom", "wb_prices_api"]}, status=202)


@api_view(["GET"])
@permission_classes([HasRepricerAccess])
def repricer_task_api(request, task_id):
    if cache.get(f"repricer-task-owner:{task_id}") != request.user.id:
        return JsonResponse({"success": False, "error": "Задача не найдена", "code": "not_found"}, status=404)
    task = AsyncResult(task_id)
    if task.state == "SUCCESS":
        return JsonResponse(json_safe({"task_status": "success", **(task.result or {})}))
    if task.state == "FAILURE":
        return JsonResponse({"success": False, "task_status": "failure", "error": "DOM-парсер завершился с ошибкой", "code": "parser_failed"}, status=502)
    return JsonResponse({"success": True, "task_status": "pending", "progress": "Открываем страницы WB и читаем DOM"})


@api_view(["POST"])
@permission_classes([HasRepricerAccess])
def repricer_rollback_api(request, run_id):
    data = parse_payload(request)
    if data.get("confirmed") is not True:
        return JsonResponse(
            {"success": False, "error": "Подтвердите откат цены", "code": "confirmation_required"},
            status=409,
        )
    run_exists = AutomationRun.objects.filter(
        pk=run_id,
        policy__automation_type="repricer",
        policy__workspace__memberships__user=request.user,
        policy__workspace__memberships__is_active=True,
        policy__workspace__memberships__role__in=("owner", "admin", "ads_manager"),
    ).exists()
    if not run_exists:
        return JsonResponse({"success": False, "error": "Запуск не найден", "code": "not_found"}, status=404)
    try:
        task = execute_repricer_rollback.apply_async(
            args=[run_id, request.user.id],
            kwargs={"request_id": getattr(request, "request_id", "")},
            queue="browser",
        )
        cache.set(f"repricer-task-owner:{task.id}", request.user.id, timeout=3600)
    except OperationalError:
        return JsonResponse({"success": False, "error": "Очередь отката временно недоступна", "code": "queue_unavailable"}, status=503)
    return JsonResponse({"success": True, "task_id": task.id, "status": "pending"}, status=202)
