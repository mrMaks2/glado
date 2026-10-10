from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, F, IntegerField, Max, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import NotFound, PermissionDenied, Throttled, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspaces.services import get_primary_workspace_membership

from .models import (
    SupportConversation,
    SupportMessage,
    SupportReadState,
    SupportTelegramDelivery,
)
from .tasks import dispatch_support_telegram_delivery


MESSAGE_LIMIT = 4000
SUBJECT_LIMIT = 160
MESSAGES_PER_MINUTE = 12


def _is_support(user):
    return bool(user and user.is_authenticated and user.is_superuser)


def _display_name(user):
    if not user:
        return "Удалённый пользователь"
    return user.get_full_name() or user.username or user.email or f"Пользователь {user.pk}"


def _validate_text(value, *, field, max_length):
    text = str(value or "").strip()
    if not text:
        raise ValidationError({field: "Поле обязательно."})
    if len(text) > max_length:
        raise ValidationError({field: f"Не более {max_length} символов."})
    return text


def _enforce_message_rate_limit(user):
    window = int(timezone.now().timestamp()) // 60
    key = f"support-message-rate:{user.pk}:{window}"
    try:
        added = cache.add(key, 1, timeout=70)
    except Exception:
        return
    if added:
        return
    try:
        count = cache.incr(key)
    except Exception:
        return
    if not isinstance(count, int):
        return
    if count > MESSAGES_PER_MINUTE:
        raise Throttled(wait=60, detail="Слишком много сообщений. Повторите через минуту.")


def _conversation_queryset(user):
    queryset = SupportConversation.objects.select_related(
        "requester",
        "workspace",
        "workspace__organization",
    )
    if _is_support(user):
        return queryset
    return queryset.filter(requester=user)


def _get_conversation(user, conversation_id, *, lock=False):
    queryset = _conversation_queryset(user)
    if lock:
        queryset = queryset.select_for_update(of=("self",))
    conversation = queryset.filter(pk=conversation_id).first()
    if not conversation:
        raise NotFound("Обращение не найдено.")
    return conversation


def _unread_count(conversation, user):
    if hasattr(conversation, "_unread_count_value"):
        return conversation._unread_count_value
    read_message_id = (
        SupportReadState.objects.filter(conversation=conversation, user=user)
        .values_list("last_read_message_id", flat=True)
        .first()
        or 0
    )
    unread_role = "customer" if _is_support(user) else "support"
    return conversation.messages.filter(
        id__gt=read_message_id,
        author_role=unread_role,
    ).count()


def _with_unread_counts(queryset, user):
    unread_role = "customer" if _is_support(user) else "support"
    read_message_subquery = SupportReadState.objects.filter(
        conversation_id=OuterRef("pk"),
        user=user,
    ).values("last_read_message_id")[:1]
    return queryset.annotate(
        _read_message_id=Coalesce(
            Subquery(read_message_subquery, output_field=IntegerField()),
            Value(0),
        )
    ).annotate(
        _unread_count_value=Count(
            "messages",
            filter=Q(
                messages__author_role=unread_role,
                messages__id__gt=F("_read_message_id"),
            ),
        )
    )


def _has_unread_messages(user):
    unread_role = "customer" if _is_support(user) else "support"
    read_message_subquery = SupportReadState.objects.filter(
        conversation_id=OuterRef("conversation_id"),
        user=user,
    ).values("last_read_message_id")[:1]
    queryset = SupportMessage.objects.filter(author_role=unread_role)
    if not _is_support(user):
        queryset = queryset.filter(conversation__requester=user)
    return queryset.annotate(
        _read_message_id=Coalesce(
            Subquery(read_message_subquery, output_field=IntegerField()),
            Value(0),
        )
    ).filter(id__gt=F("_read_message_id")).exists()


def _serialize_message(message):
    sender = message.sender
    sender_name = (
        "Поддержка GlaDO"
        if message.author_role == "support" and sender is None
        else _display_name(sender)
    )
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "body": message.body,
        "author_role": message.author_role,
        "sender": {
            "id": sender.id if sender else None,
            "name": sender_name,
            "avatar_initial": (sender_name[:1] or "G").upper(),
        },
        "created_at": message.created_at,
    }


def _serialize_conversation(conversation, user):
    requester = conversation.requester
    latest = (
        conversation._latest_message_value
        if hasattr(conversation, "_latest_message_value")
        else conversation.messages.select_related("sender").order_by("-id").first()
    )
    workspace = conversation.workspace
    return {
        "id": conversation.id,
        "subject": conversation.subject,
        "status": conversation.status,
        "status_label": conversation.get_status_display(),
        "requester": {
            "id": requester.id,
            "name": _display_name(requester),
            "email": requester.email,
            "avatar_initial": (_display_name(requester)[:1] or "U").upper(),
        },
        "workspace": (
            {
                "id": workspace.id,
                "name": workspace.name,
                "organization": workspace.organization.name,
            }
            if workspace
            else None
        ),
        "latest_message": _serialize_message(latest) if latest else None,
        "unread_count": _unread_count(conversation, user),
        "last_message_at": conversation.last_message_at,
        "created_at": conversation.created_at,
        "updated_at": conversation.updated_at,
    }


def _mark_read(conversation, user, message):
    if not message:
        return
    state, _created = SupportReadState.objects.get_or_create(
        conversation=conversation,
        user=user,
    )
    SupportReadState.objects.filter(pk=state.pk).filter(
        Q(last_read_message__isnull=True) | Q(last_read_message_id__lt=message.id)
    ).update(last_read_message=message, updated_at=timezone.now())


def _queue_telegram(message):
    delivery = SupportTelegramDelivery.objects.create(message=message)
    transaction.on_commit(
        lambda delivery_id=delivery.id: dispatch_support_telegram_delivery(delivery_id)
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def conversations_api(request):
    if request.method == "GET":
        queryset = _conversation_queryset(request.user)
        status = str(request.query_params.get("status") or "").strip()
        if status:
            valid_statuses = {value for value, _label in SupportConversation.STATUS_CHOICES}
            if status not in valid_statuses:
                raise ValidationError({"status": "Неизвестный статус обращения."})
            queryset = queryset.filter(status=status)
        query = str(request.query_params.get("q") or "").strip()
        if query and _is_support(request.user):
            queryset = queryset.filter(
                Q(subject__icontains=query)
                | Q(requester__username__icontains=query)
                | Q(requester__email__icontains=query)
                | Q(requester__first_name__icontains=query)
                | Q(requester__last_name__icontains=query)
            )
        queryset = _with_unread_counts(queryset, request.user)
        conversations = list(queryset[:100])
        conversation_ids = [conversation.id for conversation in conversations]
        latest_message_ids = (
            SupportMessage.objects.filter(conversation_id__in=conversation_ids)
            .values("conversation_id")
            .annotate(last_id=Max("id"))
            .values("last_id")
        )
        latest_messages = {
            message.conversation_id: message
            for message in SupportMessage.objects.filter(
                pk__in=Subquery(latest_message_ids)
            )
            .select_related("sender")
        }
        for conversation in conversations:
            conversation._latest_message_value = latest_messages.get(conversation.id)
        serialized = [
            _serialize_conversation(conversation, request.user)
            for conversation in conversations
        ]
        return Response(
            {
                "success": True,
                "is_support": _is_support(request.user),
                "conversations": serialized,
                "unread_total": sum(item["unread_count"] for item in serialized),
                "telegram_alerts": {
                    "configured": bool(
                        settings.TELEGRAM_BOT_TOKEN
                        and settings.TELEGRAM_SUPPORT_CHAT_ID
                    ),
                },
            }
        )

    if _is_support(request.user):
        raise PermissionDenied("Сотрудник поддержки отвечает в существующем обращении.")
    _enforce_message_rate_limit(request.user)
    subject = _validate_text(
        request.data.get("subject"),
        field="subject",
        max_length=SUBJECT_LIMIT,
    )
    body = _validate_text(
        request.data.get("message"),
        field="message",
        max_length=MESSAGE_LIMIT,
    )
    membership = get_primary_workspace_membership(request.user)
    now = timezone.now()
    with transaction.atomic():
        conversation = SupportConversation.objects.create(
            requester=request.user,
            workspace=membership.workspace if membership else None,
            subject=subject,
            status="waiting_support",
            last_message_at=now,
        )
        message = SupportMessage.objects.create(
            conversation=conversation,
            sender=request.user,
            author_role="customer",
            body=body,
        )
        SupportReadState.objects.create(
            conversation=conversation,
            user=request.user,
            last_read_message=message,
        )
        _queue_telegram(message)
    return Response(
        {
            "success": True,
            "conversation": _serialize_conversation(conversation, request.user),
        },
        status=201,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def unread_summary_api(request):
    return Response(
        {
            "success": True,
            "has_unread": _has_unread_messages(request.user),
        }
    )


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def conversation_detail_api(request, conversation_id):
    conversation = _get_conversation(request.user, conversation_id)
    if request.method == "GET":
        return Response(
            {
                "success": True,
                "conversation": _serialize_conversation(conversation, request.user),
            }
        )

    if not _is_support(request.user):
        raise PermissionDenied("Статус обращения может менять только поддержка.")
    status = str(request.data.get("status") or "").strip()
    valid_statuses = {value for value, _label in SupportConversation.STATUS_CHOICES}
    if status not in valid_statuses:
        raise ValidationError({"status": "Неизвестный статус обращения."})
    conversation.status = status
    conversation.save(update_fields=["status", "updated_at"])
    return Response(
        {
            "success": True,
            "conversation": _serialize_conversation(conversation, request.user),
        }
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def conversation_messages_api(request, conversation_id):
    if request.method == "GET":
        conversation = _get_conversation(request.user, conversation_id)
        try:
            after_id = max(int(request.query_params.get("after_id") or 0), 0)
        except (TypeError, ValueError):
            raise ValidationError({"after_id": "Некорректный идентификатор сообщения."})
        messages = list(
            conversation.messages.select_related("sender")
            .filter(id__gt=after_id)
            .order_by("id")[:200]
        )
        latest = messages[-1] if messages else conversation.messages.order_by("-id").first()
        _mark_read(conversation, request.user, latest)
        return Response(
            {
                "success": True,
                "conversation": _serialize_conversation(conversation, request.user),
                "messages": [_serialize_message(message) for message in messages],
            }
        )

    _enforce_message_rate_limit(request.user)
    body = _validate_text(
        request.data.get("message"),
        field="message",
        max_length=MESSAGE_LIMIT,
    )
    with transaction.atomic():
        conversation = _get_conversation(
            request.user,
            conversation_id,
            lock=True,
        )
        author_role = "support" if _is_support(request.user) else "customer"
        message = SupportMessage.objects.create(
            conversation=conversation,
            sender=request.user,
            author_role=author_role,
            body=body,
        )
        conversation.status = (
            "waiting_user" if author_role == "support" else "waiting_support"
        )
        conversation.last_message_at = message.created_at
        conversation.save(
            update_fields=["status", "last_message_at", "updated_at"]
        )
        _mark_read(conversation, request.user, message)
        if author_role == "customer":
            _queue_telegram(message)
    return Response(
        {
            "success": True,
            "conversation": _serialize_conversation(conversation, request.user),
            "message": _serialize_message(message),
        },
        status=201,
    )
