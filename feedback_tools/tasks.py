from celery import shared_task

from .models import AutoReplyRule
from .services import process_rule


@shared_task
def process_enabled_auto_reply_rules():
    results = []
    rules = AutoReplyRule.objects.select_related("user", "token").filter(is_enabled=True, token__deleted_at__isnull=True, token__is_active=True)
    for rule in rules:
        try:
            result = process_rule(rule, dry_run=False)
            results.append({"rule_id": rule.id, "processed": result.get("processed", 0)})
        except Exception as exc:
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results

