from celery import shared_task

from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run

from .models import AutoReplyRule
from .services import process_rule


@shared_task
def process_enabled_auto_reply_rules():
    results = []
    rules = AutoReplyRule.objects.select_related("user", "token").filter(is_enabled=True, token__deleted_at__isnull=True, token__is_active=True)
    for rule in rules:
        try:
            policy = policy_for_token(rule.token, "auto_reply", actor=rule.user)
            preview = process_rule(rule, dry_run=True)
            ensure_automation_allowed(policy, dry_run=False)
            result = process_rule(rule, dry_run=False, prepared=preview)
            for item in result.get("items", []):
                record_automation_run(
                    policy,
                    actor=rule.user,
                    entity_id=item.get("feedback_id"),
                    after={"response_text": item.get("response_text"), "rating": item.get("rating")},
                    reason="scheduled auto reply",
                    status={"sent": "applied", "manual_review": "confirmation_required",
                            "unknown": "pending", "sending": "pending", "skipped": "blocked"}.get(item.get("status"), "error"),
                    can_rollback=False,
                )
            results.append({"rule_id": rule.id, "processed": result.get("processed", 0)})
        except AutomationBlocked as exc:
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except Exception as exc:
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results

