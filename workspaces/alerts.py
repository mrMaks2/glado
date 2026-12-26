from datetime import timedelta

from django.db.models import Max, Q
from django.utils import timezone

from catalog.models import MarketplaceCabinet, SyncState
from catalog.sync_health import calculate_sync_gap, format_sync_gap_message

from .models import AutomationPolicy


MANAGED_OPERATIONAL_ALERT_PREFIXES = (
    "cabinet_stale_",
    "sync_error_",
    "automation_stale_",
)


def collect_operational_alert_specs(*, workspace=None, cabinets=None, include_partial=False, now=None):
    """Return current operational alerts without writing to the database."""
    now = now or timezone.now()
    automation_cutoff = now - timedelta(hours=2)
    specs = []

    cabinets_supplied = cabinets is not None
    if not cabinets_supplied:
        cabinets = MarketplaceCabinet.objects.filter(is_active=True).select_related(
            "token", "workspace__organization__owner"
        )
        if workspace is not None:
            cabinets = cabinets.filter(workspace=workspace)
    cabinet_list = [
        cabinet
        for cabinet in cabinets
        if cabinet.is_active and (workspace is None or cabinet.workspace_id == workspace.id)
    ]

    for cabinet in cabinet_list:
        gap = calculate_sync_gap(cabinet.last_synced_at, fallback_at=cabinet.created_at, now=now)
        if gap.is_stale:
            sync_in_progress = cabinet.token.initial_sync_status in {"pending", "running"}
            specs.append(
                {
                    "workspace": cabinet.workspace,
                    "kind": f"cabinet_stale_{cabinet.id}",
                    "title": f"Данные кабинета «{cabinet.name}» устарели",
                    "message": format_sync_gap_message(gap),
                    "severity": "warning",
                    "action_url": "/tokens",
                    "metadata": {
                        "cabinet_id": cabinet.id,
                        "token_id": cabinet.token_id,
                        "last_synced_at": gap.last_synced_at.isoformat(),
                        "elapsed_minutes": gap.elapsed_minutes,
                        "elapsed_hours": gap.elapsed_hours,
                        "elapsed_label": gap.elapsed_label,
                        "missing_days": gap.missing_days,
                        "sync_date_from": gap.date_from.isoformat() if gap.date_from else None,
                        "sync_date_to": gap.date_to.isoformat() if gap.date_to else None,
                        "sync_in_progress": sync_in_progress,
                        "can_sync_missing": bool(gap.missing_days) and not sync_in_progress,
                    },
                }
            )

    state_statuses = ["error", "partial"] if include_partial else ["error"]
    states = SyncState.objects.filter(status__in=state_statuses).select_related(
        "cabinet__workspace__organization__owner"
    )
    if workspace is not None:
        states = states.filter(cabinet__workspace=workspace)
    if cabinets_supplied:
        states = states.filter(cabinet_id__in=[cabinet.id for cabinet in cabinet_list])
    else:
        states = states.filter(cabinet__is_active=True)
    for state in states:
        if state.status == "partial":
            specs.append(
                {
                    "workspace": state.cabinet.workspace,
                    "kind": f"sync_partial_{state.id}",
                    "title": f"Неполная синхронизация: {state.entity_type}",
                    "message": state.error_message or "Источник WB вернул неполные данные.",
                    "severity": "warning",
                    "action_url": "/tokens",
                    "metadata": {"cabinet_id": state.cabinet_id, "sync_state_id": state.id},
                }
            )
            continue
        permission_error = state.error_code.lower() in {
            "401",
            "403",
            "unauthorized",
            "forbidden",
            "permission_denied",
        }
        specs.append(
            {
                "workspace": state.cabinet.workspace,
                "kind": f"sync_error_{state.id}",
                "title": "WB отозвал доступ" if permission_error else f"Ошибка синхронизации: {state.entity_type}",
                "message": state.error_message or "Источник WB временно недоступен.",
                "severity": "critical" if permission_error else "warning",
                "action_url": "/tokens",
                "metadata": {"cabinet_id": state.cabinet_id, "sync_state_id": state.id},
            }
        )

    policies = AutomationPolicy.objects.filter(kill_switch=False).select_related(
        "workspace__organization__owner"
    ).annotate(last_run_at=Max("runs__created_at", filter=Q(runs__status="applied")))
    if workspace is not None:
        policies = policies.filter(workspace=workspace)
    for policy in policies:
        if (policy.last_run_at or policy.created_at) < automation_cutoff:
            specs.append(
                {
                    "workspace": policy.workspace,
                    "kind": f"automation_stale_{policy.id}",
                    "title": f"{policy.get_automation_type_display()} давно не запускался",
                    "message": "Автоматизация разрешена, но успешного запуска не было более двух часов.",
                    "severity": "critical",
                    "action_url": "/workspace",
                    "metadata": {"policy_id": policy.id},
                }
            )

    return specs


def operational_attention_items(*, workspace, cabinets, now=None):
    specs = collect_operational_alert_specs(
        workspace=workspace,
        cabinets=cabinets,
        include_partial=True,
        now=now,
    )
    return [
        {
            "id": f"operational-{spec['kind']}",
            "severity": spec["severity"],
            "kind": spec["kind"],
            "title": spec["title"],
            "reason": spec["message"],
            "confidence": "high",
            "actions": [{"label": "Открыть", "url": spec["action_url"]}] if spec["action_url"] else [],
            **spec.get("metadata", {}),
        }
        for spec in specs
    ]
