import logging

import requests
from celery import shared_task
from django.conf import settings
from django.utils import timezone

from common.mail import send_branded_email

from .alerts import MANAGED_OPERATIONAL_ALERT_PREFIXES, collect_operational_alert_specs
from .models import Notification, NotificationDelivery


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
        send_branded_email(
            subject=f"GlaDO: {notification.title}",
            recipients=[delivery.destination],
            text_body=f"{notification.title}\n\n{notification.message}\n\n{action_url}",
            title=notification.title,
            paragraphs=[notification.message],
            action_label="Открыть в GlaDO",
            action_url=action_url,
            preheader=notification.message,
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


def refresh_operational_alerts(*, workspace=None, now=None):
    """Persist operational alerts for background delivery and notification history."""
    now = now or timezone.now()
    specs = collect_operational_alert_specs(workspace=workspace, now=now)
    created = 0
    active_kinds = {prefix: [] for prefix in MANAGED_OPERATIONAL_ALERT_PREFIXES}
    for spec in specs:
        created += _create_open_alert(**spec)
        for prefix in MANAGED_OPERATIONAL_ALERT_PREFIXES:
            if spec["kind"].startswith(prefix):
                active_kinds[prefix].append(spec["kind"])
                break

    for prefix, kinds in active_kinds.items():
        notifications = Notification.objects.filter(
            kind__startswith=prefix,
            status__in=("new", "read"),
        )
        if workspace is not None:
            notifications = notifications.filter(workspace=workspace)
        notifications.exclude(kind__in=kinds).update(status="resolved", resolved_at=now)
    return created


@shared_task
def scan_operational_alerts():
    return {"created": refresh_operational_alerts()}
