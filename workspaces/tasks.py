import logging
from datetime import timedelta

import requests
from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from catalog.models import MarketplaceCabinet, SyncState

from .models import AutomationPolicy, Notification, NotificationDelivery


logger = logging.getLogger(__name__)


def _send_delivery(delivery):
    notification = delivery.notification
    if not delivery.destination:
        return "skipped", "Не задан адрес назначения"
    if delivery.channel == "email":
        action_url = (
            f"{settings.FRONTEND_URL.rstrip('/')}{notification.action_url}"
            if notification.action_url
            else settings.FRONTEND_URL
        )
        send_mail(
            subject=f"GlaDO: {notification.title}",
            message=f"{notification.message}\n\n{action_url}",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[delivery.destination],
            fail_silently=False,
        )
        return "sent", ""
    if delivery.channel == "telegram":
        if not settings.TELEGRAM_BOT_TOKEN:
            return "skipped", "TELEGRAM_BOT_TOKEN не настроен"
        response = requests.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": delivery.destination,
                "text": f"{notification.title}\n\n{notification.message}",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        response.raise_for_status()
        return "sent", ""
    return "skipped", "Канал не поддерживается"


@shared_task
def send_pending_notification_deliveries(batch_size=50):
    ids = list(
        NotificationDelivery.objects.filter(status__in=["queued", "error"], attempts__lt=5)
        .order_by("created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    sent = 0
    for delivery in NotificationDelivery.objects.select_related("notification").filter(id__in=ids):
        delivery.attempts += 1
        try:
            delivery.status, delivery.last_error = _send_delivery(delivery)
        except (requests.RequestException, OSError, ValueError) as exc:
            delivery.status = "error"
            delivery.last_error = str(exc)[:2000]
            logger.warning("Notification delivery %s failed: %s", delivery.id, exc)
        if delivery.status == "sent":
            delivery.delivered_at = timezone.now()
            sent += 1
        delivery.save(
            update_fields=["attempts", "status", "last_error", "delivered_at", "updated_at"]
        )
    return {"processed": len(ids), "sent": sent}


def _create_open_alert(*, workspace, kind, title, message, severity, action_url, metadata):
    existing = Notification.objects.filter(
        workspace=workspace,
        kind=kind,
        status__in=("new", "read"),
    ).first()
    if existing:
        changed_fields = []
        current_values = {
            "title": title,
            "message": message,
            "severity": severity,
            "action_url": action_url,
            "metadata": metadata,
        }
        for field, value in current_values.items():
            if getattr(existing, field) != value:
                setattr(existing, field, value)
                changed_fields.append(field)
        if changed_fields:
            existing.save(update_fields=changed_fields)
        return False
    Notification.objects.create(
        workspace=workspace,
        user=workspace.organization.owner,
        kind=kind,
        title=title,
        message=message,
        severity=severity,
        action_url=action_url,
        channels=["in_app", "email"],
        metadata=metadata,
    )
    return True


@shared_task
def scan_operational_alerts():
    now = timezone.now()
    cabinet_cutoff = now - timedelta(hours=settings.CABINET_STALE_AFTER_HOURS)
    automation_cutoff = now - timedelta(hours=2)
    created = 0
    stale_cabinet_kinds = []
    for cabinet in MarketplaceCabinet.objects.filter(is_active=True).select_related(
        "workspace__organization__owner"
    ):
        kind = f"cabinet_stale_{cabinet.id}"
        last_update = cabinet.last_synced_at or cabinet.created_at
        if last_update <= cabinet_cutoff:
            stale_cabinet_kinds.append(kind)
            created += _create_open_alert(
                workspace=cabinet.workspace,
                kind=kind,
                title=f"Данные кабинета «{cabinet.name}» устарели",
                message="Успешной синхронизации не было 48 часов или более.",
                severity="warning",
                action_url="/tokens",
                metadata={"cabinet_id": cabinet.id, "last_synced_at": str(cabinet.last_synced_at or "")},
            )
    Notification.objects.filter(
        kind__startswith="cabinet_stale_",
        status__in=("new", "read"),
    ).exclude(kind__in=stale_cabinet_kinds).update(status="resolved", resolved_at=now)
    for state in SyncState.objects.filter(status="error").select_related(
        "cabinet__workspace__organization__owner"
    ):
        permission_error = state.error_code.lower() in {"401", "403", "unauthorized", "forbidden", "permission_denied"}
        created += _create_open_alert(
            workspace=state.cabinet.workspace,
            kind=f"sync_error_{state.id}",
            title="WB отозвал доступ" if permission_error else f"Ошибка синхронизации: {state.entity_type}",
            message=state.error_message or "Источник WB временно недоступен.",
            severity="critical" if permission_error else "warning",
            action_url="/tokens",
            metadata={"cabinet_id": state.cabinet_id, "sync_state_id": state.id},
        )
    for policy in AutomationPolicy.objects.filter(kill_switch=False).select_related(
        "workspace__organization__owner"
    ):
        last_run = policy.runs.order_by("-created_at").first()
        if not last_run or last_run.created_at < automation_cutoff:
            created += _create_open_alert(
                workspace=policy.workspace,
                kind=f"automation_stale_{policy.id}",
                title=f"{policy.get_automation_type_display()} давно не запускался",
                message="Автоматизация разрешена, но успешного запуска не было более двух часов.",
                severity="critical",
                action_url="/workspace",
                metadata={"policy_id": policy.id},
            )
    return {"created": created}
