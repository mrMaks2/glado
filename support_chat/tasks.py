import logging

import requests
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import SupportTelegramDelivery


logger = logging.getLogger(__name__)


def dispatch_support_telegram_delivery(delivery_id):
    """Wake Celery without losing the durable delivery when the broker is unavailable."""
    try:
        send_support_telegram_delivery.delay(delivery_id)
    except Exception:
        logger.exception(
            "Could not dispatch support Telegram delivery %s; beat will retry it",
            delivery_id,
        )


def _telegram_payload(delivery):
    message = delivery.message
    conversation = message.conversation
    requester = conversation.requester
    requester_name = (
        requester.get_full_name()
        or requester.username
        or requester.email
        or f"Пользователь {requester.pk}"
    )
    workspace = conversation.workspace
    workspace_label = (
        f"{workspace.organization.name} / {workspace.name}"
        if workspace
        else "не выбран"
    )
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    conversation_url = f"{frontend_url}/support?conversation={conversation.id}"
    text = "\n".join(
        [
            "🔔 Новое сообщение в поддержке GlaDO",
            "",
            f"Обращение: #{conversation.id} — {conversation.subject}",
            f"Пользователь: {requester_name}",
            f"Email: {requester.email or 'не указан'}",
            f"Рабочий стол: {workspace_label}",
            "",
            message.body[:2200],
        ]
    )
    return {
        "chat_id": settings.TELEGRAM_SUPPORT_CHAT_ID,
        "text": text,
        "disable_web_page_preview": True,
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть обращение", "url": conversation_url}]
            ]
        },
    }


def _deliver(delivery_id):
    with transaction.atomic():
        delivery = (
            SupportTelegramDelivery.objects.select_for_update(of=("self",))
            .select_related(
                "message__conversation__requester",
                "message__conversation__workspace__organization",
            )
            .filter(
                pk=delivery_id,
                status__in=("queued", "error"),
                attempts__lt=5,
            )
            .first()
        )
        if not delivery:
            return "ignored"

        delivery.attempts += 1
        if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_SUPPORT_CHAT_ID:
            delivery.status = "skipped"
            delivery.last_error = "Telegram поддержки не настроен"
        else:
            try:
                response = requests.post(
                    f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
                    json=_telegram_payload(delivery),
                    timeout=(5, 15),
                )
                response.raise_for_status()
            except requests.RequestException as exc:
                delivery.status = "error"
                delivery.last_error = str(exc)[:2000]
                logger.warning(
                    "Support Telegram delivery %s failed: %s",
                    delivery.id,
                    exc,
                )
            else:
                delivery.status = "sent"
                delivery.last_error = ""
                delivery.delivered_at = timezone.now()
        delivery.save(
            update_fields=[
                "attempts",
                "status",
                "last_error",
                "delivered_at",
                "updated_at",
            ]
        )
        return delivery.status


@shared_task
def send_support_telegram_delivery(delivery_id):
    return _deliver(delivery_id)


@shared_task
def send_pending_support_telegram_deliveries(batch_size=50):
    delivery_ids = list(
        SupportTelegramDelivery.objects.filter(
            status__in=("queued", "error"),
            attempts__lt=5,
        )
        .order_by("created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    results = {"sent": 0, "error": 0, "skipped": 0, "ignored": 0}
    for delivery_id in delivery_ids:
        status = _deliver(delivery_id)
        results[status] = results.get(status, 0) + 1
    return results
