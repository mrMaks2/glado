from celery import shared_task
from django.contrib.auth import get_user_model
from django.core.cache import cache

from accounts.usage import public_data_authorized
from workspaces.services import ensure_token_role
from .models import SeoTrackingRule
from .services import run_seo_tracking_rule, serialize_seo_rule


def _tracker_lock_key(rule_id):
    return f"search_tools:seo-tracker:{rule_id}:lock"


def _run_rule_with_lock(rule):
    lock_key = _tracker_lock_key(rule.id)
    if not cache.add(lock_key, "1", timeout=30 * 60):
        return {"success": False, "code": "already_running", "error": "Этот трекер уже выполняется"}
    try:
        snapshots = run_seo_tracking_rule(rule)
        return {
            "success": True,
            "snapshots": snapshots,
            "rule": serialize_seo_rule(rule),
        }
    finally:
        cache.delete(lock_key)


@shared_task
def execute_seo_tracker(rule_id, actor_id):
    actor = get_user_model().objects.get(pk=actor_id)
    rule = SeoTrackingRule.objects.select_related("token").get(pk=rule_id)
    from common.wb_api import get_accessible_wb_tokens

    if not get_accessible_wb_tokens(actor).filter(pk=rule.token_id).exists():
        return {"success": False, "code": "forbidden", "error": "Нет доступа к кабинету трекера"}
    ensure_token_role(actor, rule.token, "search_seo")
    return _run_rule_with_lock(rule)


@shared_task
def process_enabled_seo_trackers():
    if not public_data_authorized("search"):
        return []
    results = []
    rules = SeoTrackingRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            ensure_token_role(rule.user, rule.token, "search_seo")
            result = _run_rule_with_lock(rule)
            results.append(
                {
                    "rule_id": rule.id,
                    "snapshots": len(result.get("snapshots") or []),
                    **({"skipped": result.get("error")} if not result.get("success") else {}),
                }
            )
        except Exception as exc:
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
