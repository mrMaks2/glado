import logging
from collections import defaultdict
from datetime import datetime, time, timedelta

import requests
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from accounts.models import Subscription
from workspaces.models import Organization, Workspace

from .models import (
    SubscriptionExpiryNotice,
    SupportConversation,
    SupportMessage,
    SupportTelegramDelivery,
)


logger = logging.getLogger(__name__)


def _days_label(value):
    value = max(int(value), 0)
    remainder100 = value % 100
    remainder10 = value % 10
    if 11 <= remainder100 <= 14:
        word = "дней"
    elif remainder10 == 1:
        word = "день"
    elif 2 <= remainder10 <= 4:
        word = "дня"
    else:
        word = "дней"
    return f"{value} {word}"


def _expiry_timing(days_left):
    return "сегодня" if days_left <= 0 else f"через {_days_label(days_left)}"


def _expiry_message(subscription, organization, days_left):
    plan_label = subscription.get_plan_display()
    end_date = timezone.localtime(subscription.end_date).strftime("%d.%m.%Y")
    paragraphs = [
        (
            f"Подписка «{plan_label}» организации «{organization.name}» "
            f"заканчивается {_expiry_timing(days_left)} — {end_date}."
        )
    ]

    if subscription.next_plan:
        paragraphs.append(
            f"После этой даты будет подключён тариф «{subscription.get_next_plan_display()}»."
        )
    elif subscription.auto_renew and not subscription.cancel_at_period_end:
        paragraphs.append(
            "Автопродление включено. Проверьте способ оплаты, чтобы доступ к инструментам не прерывался."
        )
    elif subscription.plan == "trial":
        paragraphs.append(
            "Выберите подходящий тариф в разделе «Тариф и платежи», чтобы сохранить доступ к инструментам."
        )
    else:
        paragraphs.append(
            "Продлите подписку в разделе «Тариф и платежи», чтобы сохранить доступ к инструментам."
        )
    return "\n\n".join(paragraphs)


def _create_subscription_expiry_notice(
    *, subscription, organization, workspace, days_before, now
):
    days_left = max(
        (
            timezone.localdate(subscription.end_date)
            - timezone.localdate(now)
        ).days,
        0,
    )
    with transaction.atomic():
        notice, created = SubscriptionExpiryNotice.objects.get_or_create(
            subscription=subscription,
            organization=organization,
            subscription_end=subscription.end_date,
            defaults={"days_before": days_before},
        )
        if not created:
            return False

        conversation = SupportConversation.objects.create(
            requester=organization.owner,
            workspace=workspace,
            subject=f"Подписка заканчивается {_expiry_timing(days_left)}",
            status="waiting_user",
            last_message_at=now,
        )
        message = SupportMessage.objects.create(
            conversation=conversation,
            sender=None,
            author_role="support",
            body=_expiry_message(subscription, organization, days_left),
        )
        conversation.last_message_at = message.created_at
        conversation.save(update_fields=["last_message_at", "updated_at"])
        notice.conversation = conversation
        notice.message = message
        notice.save(update_fields=["conversation", "message"])
    return True


@shared_task
def notify_expiring_subscriptions(days_before=None):
    """Send one support-chat reminder per organization and billing period."""

    configured_days = (
        days_before
        if days_before is not None
        else getattr(settings, "SUBSCRIPTION_EXPIRY_NOTICE_DAYS", 5)
    )
    days_before = max(int(configured_days), 1)
    now = timezone.now()
    deadline_date = timezone.localdate(now) + timedelta(days=days_before)
    deadline = timezone.make_aware(
        datetime.combine(deadline_date, time.max),
        timezone.get_current_timezone(),
    )
    subscriptions = list(
        Subscription.objects.filter(
            is_active=True,
            plan__in=("trial", "beginner", "advanced"),
            end_date__gt=now,
            end_date__lte=deadline,
        )
        .select_related("user")
        .order_by("end_date", "id")
    )

    organizations_by_owner = defaultdict(list)
    owner_ids = {subscription.user_id for subscription in subscriptions}
    active_workspaces = Workspace.objects.filter(is_active=True).order_by("id")
    organizations = (
        Organization.objects.filter(owner_id__in=owner_ids)
        .select_related("owner")
        .prefetch_related(
            Prefetch(
                "workspaces",
                queryset=active_workspaces,
                to_attr="active_workspaces",
            )
        )
        .order_by("id")
    )
    for organization in organizations:
        organizations_by_owner[organization.owner_id].append(organization)

    result = {
        "subscriptions": len(subscriptions),
        "organizations": 0,
        "created": 0,
        "already_sent": 0,
    }
    for subscription in subscriptions:
        for organization in organizations_by_owner[subscription.user_id]:
            result["organizations"] += 1
            workspace = (
                organization.active_workspaces[0]
                if organization.active_workspaces
                else None
            )
            created = _create_subscription_expiry_notice(
                subscription=subscription,
                organization=organization,
                workspace=workspace,
                days_before=days_before,
                now=now,
            )
            result["created" if created else "already_sent"] += 1
    return result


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
