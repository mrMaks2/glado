from celery import shared_task

from .models import SeoTrackingRule
from .services import run_seo_tracking_rule


@shared_task
def process_enabled_seo_trackers():
    results = []
    rules = SeoTrackingRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            snapshots = run_seo_tracking_rule(rule)
            results.append({"rule_id": rule.id, "snapshots": len(snapshots)})
        except Exception as exc:
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results
