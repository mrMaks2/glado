from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasAbTestsAccess, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token
from workspaces.services import ensure_token_role

from .models import ABTest
from .services import (
    ABTestError,
    ab_test_usage,
    cancel_test,
    complete_test,
    create_test,
    enqueue_test,
    exclude_interval,
    exclude_variant,
    install_variant,
    pause_test,
    processing_lock,
    stop_test,
    restore_original_gallery,
    resume_test,
    serialize_test,
    skip_variant,
)


def error_response(exc):
    payload = {"success": False, "error": str(exc)}
    if getattr(exc, "details", None):
        payload["details"] = exc.details
    return JsonResponse(json_safe(payload), status=getattr(exc, "status_code", 400))


def user_test(request, test_id):
    return get_object_or_404(
        ABTest.objects.select_related("token", "current_variant"),
        id=test_id,
        token__in=get_accessible_wb_tokens(request.user),
    )


@api_view(["GET", "POST"])
@permission_classes([HasAbTestsAccess])
def ab_tests_api(request):
    if request.method == "GET":
        active = [
            serialize_test(test)
            for test in ABTest.objects.select_related(
                "token",
                "current_variant",
            )
            .filter(token__in=get_accessible_wb_tokens(request.user), archived_at__isnull=True)
            .prefetch_related("variants")
        ]
        archive = [
            serialize_test(test)
            for test in ABTest.objects.select_related(
                "token",
                "current_variant",
            )
            .filter(token__in=get_accessible_wb_tokens(request.user), archived_at__isnull=False)
            .prefetch_related("variants")[:100]
        ]
        return JsonResponse(json_safe({"success": True, "tests": active, "archive": archive,
                                       "usage": ab_test_usage(request.user)}))

    try:
        data = parse_payload(request)
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "ab_tests")
        test = create_test(
            request.user,
            data,
            variant_files=request.FILES.getlist("variant_files"),
        )
        enqueue_test(test, countdown=1)
    except ABTestError as exc:
        return error_response(exc)
    return JsonResponse(json_safe({"success": True, "test": serialize_test(test, detail=True)}), status=201)


@api_view(["GET"])
@permission_classes([HasAbTestsAccess])
def ab_test_detail_api(request, test_id):
    test = user_test(request, test_id)
    return JsonResponse(json_safe({"success": True, "test": serialize_test(test, detail=True)}))


@api_view(["POST"])
@permission_classes([HasAbTestsAccess])
def ab_test_action_api(request, test_id):
    with processing_lock(test_id) as acquired:
        if not acquired:
            return error_response(ABTestError("Выполняется шаг теста. Повторите действие через несколько секунд.", status_code=409))
        return apply_test_action(request, test_id)


def apply_test_action(request, test_id):
    test = user_test(request, test_id)
    ensure_token_role(request.user, test.token, "ab_tests")
    data = parse_payload(request)
    action = str(data.get("action") or "").strip()
    try:
        if test.archived_at or test.status in (ABTest.STATUS_COMPLETED, ABTest.STATUS_CANCELLED, ABTest.STATUS_FAILED):
            if action not in ("install_variant", "restore_original"):
                raise ABTestError("Тест уже завершён. Его результаты доступны только для просмотра.", status_code=409)
            if ABTest.objects.filter(token=test.token, nm_id=test.nm_id, status__in=ABTest.ACTIVE_STATUSES).exclude(pk=test.pk).exists():
                raise ABTestError("Для этого товара уже идёт другой тест. Сначала остановите его.", status_code=409)
        if action == "stop":
            stop_test(test)
        elif action == "pause":
            pause_test(test)
        elif action == "resume":
            resume_test(test)
        elif action == "next":
            skip_variant(test)
        elif action == "repeat":
            skip_variant(test, repeat=True)
        elif action == "exclude_interval":
            exclude_interval(test, data.get("interval_id"), included=False)
        elif action == "include_interval":
            exclude_interval(test, data.get("interval_id"), included=True)
        elif action == "exclude_variant":
            exclude_variant(test, data.get("variant_id"))
        elif action == "complete":
            complete_test(
                test,
                final_action=data.get("final_action"),
                winner_variant_id=data.get("winner_variant_id"),
            )
        elif action == "cancel":
            cancel_test(test, restore_original=bool(data.get("restore_original", True)))
        elif action == "restore_original":
            restore_original_gallery(test)
        elif action == "install_variant":
            install_variant(test, data.get("variant_id"))
        else:
            raise ABTestError("Неизвестное действие")
    except ABTestError as exc:
        return error_response(exc)

    test = user_test(request, test_id)
    return JsonResponse(json_safe({"success": True, "test": serialize_test(test, detail=True)}))
