from celery import shared_task

from .models import AutoBidderRule
from .services import run_autobidder_rule


@shared_task
def process_enabled_autobidder_rules():
    results = []
    rules = AutoBidderRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            result = run_autobidder_rule(rule, dry_run=False)
            results.append({"rule_id": rule.id, "status": result.get("status"), "decisions": len(result.get("decisions", []))})
        except Exception as exc:
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
