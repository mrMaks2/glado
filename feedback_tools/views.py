from common.wb_transport import wb_access
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasAutoRepliesAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_accessible_wb_tokens, get_user_wb_token
from workspaces.automation import (
    AutomationBlocked,
    ensure_automation_allowed,
    policy_for_token,
    record_automation_run,
)
from workspaces.services import ensure_token_role

from .models import AutoReplyRule, FeedbackReplyLog
from .services import article_pool_capacity, normalize_article_pools, normalize_text_pool, process_rule, serialize_rule


def _get_or_create_rule(user, token_id):
    token = get_user_wb_token(user, token_id)
    rule, _ = AutoReplyRule.objects.get_or_create(
        user=token.user,
        token=token,
        defaults={
            "ratings": [5],
            "common_pool": ["Здравствуйте! Спасибо за отзыв и высокую оценку. Нам очень приятно, что товар вам понравился!"],
        },
    )
    return rule


@api_view(["GET", "POST"])
@permission_classes([HasAutoRepliesAccess])
def feedback_rules_api(request):
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                rule = _get_or_create_rule(request.user, token_id)
                rules = [serialize_rule(rule)]
            except ValidationError as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
        else:
            rules = [serialize_rule(rule) for rule in AutoReplyRule.objects.select_related("token").filter(token__in=get_accessible_wb_tokens(request.user)).order_by("token__token_name")]
        logs = list(
            FeedbackReplyLog.objects.filter(token__in=get_accessible_wb_tokens(request.user))
            .select_related("token")
            .order_by("-created_at")[:20]
            .values("feedback_id", "nm_id", "rating", "response_text", "status", "error", "created_at", "token__token_name")
        )
        return JsonResponse(json_safe({"success": True, "rules": rules, "logs": logs}))

    data = parse_payload(request)
    try:
        rule = _get_or_create_rule(request.user, data.get("token_id"))
        ensure_token_role(request.user, rule.token, "auto_replies")
    except ValidationError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    try:
        rejected = _validate_options(rule, data)
    except (TypeError, ValueError, AttributeError):
        return JsonResponse({"success": False, "error":"Проверьте параметры правила"}, status=400)
    if rejected is not None:
        return rejected
    rule.save()
    return JsonResponse(json_safe({"success": True, "rule": serialize_rule(rule)}))


@api_view(["POST"])
@permission_classes([HasAutoRepliesAccess])
def feedback_run_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "auto_replies")
        dry_run = bool(data.get("dry_run", True))
        if not dry_run and not wb_access(effect="reply"):
            return JsonResponse({"success": False, "error": "Запись в WB отключена", "code": "write_disabled"}, status=403)
        if "draft" in data:
            if not dry_run:
                raise ValueError("Черновик доступен только для проверки")
            rule = AutoReplyRule.objects.filter(user=token.user, token=token).first()
            if rule is None:
                raise ValueError("Сначала откройте настройки кабинета")
            rejected = _validate_options(rule, data["draft"])
            if rejected is not None:
                return rejected
            rule._preview_only = True
            return JsonResponse(json_safe({"success": True, **process_rule(rule, dry_run=True,
                limit=rule.daily_limit), "rule": serialize_rule(rule)}))
        rule = _get_or_create_rule(request.user, token.pk)
        limit = int(data.get("limit") or rule.daily_limit)
        policy = policy_for_token(rule.token, "auto_reply", actor=request.user)
        preview = process_rule(rule, dry_run=True, limit=limit)
        ensure_automation_allowed(policy, dry_run=dry_run)
        result = preview if dry_run else process_rule(rule, dry_run=False, limit=limit, prepared=preview)
        for item in result.get("items", []):
            record_automation_run(
                policy,
                actor=request.user,
                entity_id=item.get("feedback_id"),
                after={"response_text": item.get("response_text"), "rating": item.get("rating")},
                reason="Ответ на отзыв после предпросмотра",
                status="preview" if dry_run else {
                    "sent": "applied", "manual_review": "confirmation_required",
                    "unknown": "pending", "sending": "pending", "skipped": "blocked",
                }.get(item.get("status"), "error"),
                request_id=getattr(request, "request_id", ""),
                can_rollback=False,
            )
    except AutomationBlocked as exc:
        if "policy" in locals():
            record_automation_run(
                policy,
                actor=request.user,
                reason=str(exc),
                status="blocked",
                request_id=getattr(request, "request_id", ""),
            )
        return JsonResponse({"success": False, "error": str(exc), "code": exc.code}, status=409)
    except (ValidationError, ValueError, TypeError, AttributeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    except WBAPIError as exc:
        return JsonResponse({"success": False, "error": str(exc), "details": exc.payload}, status=502)

    return JsonResponse(json_safe({"success": True, **result, "rule": serialize_rule(rule)}))


def _validate_options(rule, data):
    if not isinstance(data, dict):
        raise ValueError("Проверьте параметры правила")
    ratings = data.get("ratings") or [5]
    rule.name = data.get("name") or rule.name
    rule.is_enabled = bool(data.get("is_enabled"))
    rule.ratings = sorted({int(value) for value in ratings})
    rule.only_unanswered = bool(data.get("only_unanswered", True))
    rule.daily_limit = max(1, int(data.get("daily_limit") or 30))
    common_pool = normalize_text_pool(data.get("common_pool"))
    article_pools = normalize_article_pools(data.get("article_pools") or {})
    capacity = article_pool_capacity(rule)
    article_pool_limit = capacity["article_pool_limit"]
    if len(article_pools) > article_pool_limit:
        limited_by_plan = capacity["article_pool_limited_by_plan"]
        return JsonResponse(
            {
                "success": False,
                "error": (
                    f"Тариф разрешает настроить автоответы максимум для {article_pool_limit} товаров."
                    if limited_by_plan
                    else (
                        f"Для выбранного токена можно создать не более {article_pool_limit} "
                        "пулов по артикулам. Количество пулов не может превышать "
                        "количество доступных товаров."
                    )
                ),
                "code": "plan_limit" if limited_by_plan else "article_pool_limit",
                **capacity,
            },
            status=409,
        )
    rule.common_pool = common_pool
    rule.article_pools = article_pools
    if not all(1 <= rating <= 5 for rating in rule.ratings):
        raise ValueError("Оценка должна быть от 1 до 5")
