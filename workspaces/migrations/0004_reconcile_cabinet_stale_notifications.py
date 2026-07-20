from datetime import timedelta

from django.db import migrations
from django.utils import timezone


STALE_AFTER = timedelta(hours=48)
CURRENT_MESSAGE = "Успешной синхронизации не было 48 часов или более."


def reconcile_cabinet_stale_notifications(apps, schema_editor):
    MarketplaceCabinet = apps.get_model("catalog", "MarketplaceCabinet")
    Notification = apps.get_model("workspaces", "Notification")
    now = timezone.now()
    cutoff = now - STALE_AFTER
    cabinets = {item.id: item for item in MarketplaceCabinet.objects.all()}

    alerts = Notification.objects.filter(
        kind__startswith="cabinet_stale_",
        status__in=("new", "read"),
    )
    for alert in alerts.iterator():
        try:
            cabinet_id = int(alert.kind.removeprefix("cabinet_stale_"))
        except (TypeError, ValueError):
            alert.status = "resolved"
            alert.resolved_at = now
            alert.save(update_fields=["status", "resolved_at"])
            continue

        cabinet = cabinets.get(cabinet_id)
        last_update = (cabinet.last_synced_at or cabinet.created_at) if cabinet else None
        if not cabinet or not cabinet.is_active or not last_update or last_update > cutoff:
            alert.status = "resolved"
            alert.resolved_at = now
            alert.save(update_fields=["status", "resolved_at"])
            continue

        metadata = dict(alert.metadata or {})
        metadata.update(
            {
                "cabinet_id": cabinet.id,
                "last_synced_at": str(cabinet.last_synced_at or ""),
            }
        )
        alert.title = f"Данные кабинета «{cabinet.name}» устарели"
        alert.message = CURRENT_MESSAGE
        alert.severity = "warning"
        alert.action_url = "/tokens"
        alert.metadata = metadata
        alert.save(update_fields=["title", "message", "severity", "action_url", "metadata"])


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0003_backfill_catalog"),
        ("workspaces", "0003_workspacetask"),
    ]

    operations = [
        migrations.RunPython(reconcile_cabinet_stale_notifications, migrations.RunPython.noop),
    ]
