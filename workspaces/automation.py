import json
from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ObjectDoesNotExist
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from .models import AuditEvent, AutomationPolicy, AutomationRun, Notification


class AutomationBlocked(Exception):
    def __init__(self, message, *, code="automation_blocked"):
        self.code = code
        super().__init__(message)


def policy_for_token(token, automation_type, *, actor=None):
    try:
        cabinet = token.cabinet
    except ObjectDoesNotExist as exc:
        raise AutomationBlocked("Сначала завершите синхронизацию кабинета", code="cabinet_not_ready") from exc
    policy, _ = AutomationPolicy.objects.get_or_create(
        workspace=cabinet.workspace,
        cabinet=cabinet,
        automation_type=automation_type,
        defaults={"updated_by": actor},
    )
    return policy


def _decimal(value, default="0"):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _recorded_change_percent(run):
    for key in ("price", "bid", "value"):
        before = _decimal((run.before or {}).get(key))
        after = _decimal((run.after or {}).get(key))
        if before:
            return abs(after - before) / abs(before) * Decimal("100")
    return Decimal("0")


def _daily_change_percent(policy, entity_id):
    start = timezone.make_aware(datetime.combine(timezone.localdate(), time.min))
    runs = AutomationRun.objects.filter(
        policy=policy,
        entity_id=str(entity_id or ""),
        status__in=("applied", "rolled_back"),
        created_at__gte=start,
    ).only("before", "after")
    return sum((_recorded_change_percent(run) for run in runs), Decimal("0"))


def ensure_automation_allowed(
    policy,
    *,
    dry_run,
    confirmed=False,
    change_percent=None,
    entity_changes=None,
    target_values=None,
    projected_budget=None,
):
    if dry_run:
        return
    if policy.kill_switch:
        raise AutomationBlocked("Глобальный стоп включён. Сначала разрешите применение изменений.", code="kill_switch")
    schedule = policy.schedule or {}
    if schedule.get("enabled"):
        now = timezone.localtime().time()
        try:
            start = time.fromisoformat(schedule.get("start", "00:00"))
            end = time.fromisoformat(schedule.get("end", "23:59"))
        except ValueError as exc:
            raise AutomationBlocked("В политике задано неверное расписание", code="invalid_schedule") from exc
        within_schedule = start <= now <= end if start <= end else now >= start or now <= end
        if not within_schedule:
            raise AutomationBlocked("Применение вне разрешённого расписания", code="outside_schedule")

    values = [_decimal(value) for value in (target_values or [])]
    if policy.min_value is not None and any(value < policy.min_value for value in values):
        raise AutomationBlocked("Новое значение ниже минимального лимита политики", code="min_value_exceeded")
    if policy.max_value is not None and any(value > policy.max_value for value in values):
        raise AutomationBlocked("Новое значение выше максимального лимита политики", code="max_value_exceeded")

    requested_change = _decimal(change_percent).copy_abs() if change_percent is not None else Decimal("0")
    if requested_change >= policy.anomaly_threshold_percent:
        policy.kill_switch = True
        policy.save(update_fields=["kill_switch", "updated_at"])
        raise AutomationBlocked(
            "Обнаружено аномальное изменение; автоматизация аварийно остановлена",
            code="anomaly_detected",
        )
    if requested_change > policy.max_step_percent:
        raise AutomationBlocked("Изменение превышает максимально допустимый шаг", code="step_limit_exceeded")

    for change in entity_changes or []:
        entity_id = str(change.get("entity_id") or "")
        current_change = _decimal(change.get("percent") or 0).copy_abs()
        if _daily_change_percent(policy, entity_id) + current_change > policy.max_daily_change_percent:
            raise AutomationBlocked(
                f"Артикул {entity_id or 'без идентификатора'} достиг суточного лимита изменений",
                code="daily_change_limit_exceeded",
            )

    budget = _decimal(projected_budget) if projected_budget is not None else Decimal("0")
    if policy.daily_budget > 0 and budget > policy.daily_budget:
        raise AutomationBlocked("Дневной бюджет превышает лимит политики", code="daily_budget_exceeded")

    if requested_change >= policy.confirmation_threshold_percent and not confirmed:
        raise AutomationBlocked("Крупное изменение требует явного подтверждения", code="confirmation_required")


def record_automation_run(
    policy,
    *,
    actor=None,
    entity_id="",
    before=None,
    after=None,
    reason="",
    status="preview",
    request_id="",
    can_rollback=False,
    rollback_of=None,
):
    # Prices/bids and nested decision details may contain Decimal values from
    # model fields. Preserve their exact decimal representation in both logs.
    before = json.loads(json.dumps(before or {}, cls=DjangoJSONEncoder))
    after = json.loads(json.dumps(after or {}, cls=DjangoJSONEncoder))
    run = AutomationRun.objects.create(
        policy=policy,
        actor=actor,
        entity_id=str(entity_id or ""),
        before=before or {},
        after=after or {},
        reason=reason,
        status=status,
        request_id=request_id,
        can_rollback=can_rollback,
        rollback_of=rollback_of,
    )
    if policy.automation_type == "autobidder" and status == "pending":
        from unit_economics.execution_locks import attach_pending_bid_run
        attach_pending_bid_run(policy, run)
    AuditEvent.objects.create(
        workspace=policy.workspace,
        actor=actor,
        action=f"{policy.automation_type}_{status}",
        entity_type=policy.automation_type,
        entity_id=str(entity_id or ""),
        reason=reason,
        before=before or {},
        after=after or {},
        request_id=request_id,
    )
    if status in {"blocked", "error"}:
        Notification.objects.create(
            workspace=policy.workspace,
            user=actor,
            kind=f"automation_{status}",
            title=f"{policy.get_automation_type_display()}: {policy.get_status_display() if hasattr(policy, 'get_status_display') else status}",
            message=reason or "Автоматизация остановлена политикой безопасности.",
            severity="critical" if status == "error" else "warning",
            action_url=f"/{policy.automation_type}",
            channels=policy.notification_channels,
        )
    return run
