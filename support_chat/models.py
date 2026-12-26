from django.conf import settings
from django.db import models


class SupportConversation(models.Model):
    STATUS_CHOICES = [
        ("waiting_support", "Ожидает поддержки"),
        ("waiting_user", "Ожидает пользователя"),
        ("resolved", "Решено"),
    ]

    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="support_conversations",
    )
    workspace = models.ForeignKey(
        "workspaces.Workspace",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_conversations",
    )
    subject = models.CharField(max_length=160)
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default="waiting_support",
        db_index=True,
    )
    last_message_at = models.DateTimeField(db_index=True)
    legal_hold = models.BooleanField(default=False, verbose_name="Сохранить для спора или расследования")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_message_at", "-id"]
        indexes = [
            models.Index(fields=["requester", "last_message_at"]),
            models.Index(fields=["status", "last_message_at"]),
        ]

    def __str__(self):
        return f"#{self.pk} {self.subject}"


class SupportMessage(models.Model):
    AUTHOR_ROLE_CHOICES = [
        ("customer", "Пользователь"),
        ("support", "Поддержка"),
    ]

    conversation = models.ForeignKey(
        SupportConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_messages",
    )
    author_role = models.CharField(max_length=16, choices=AUTHOR_ROLE_CHOICES)
    body = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["conversation", "id"])]


class SupportReadState(models.Model):
    conversation = models.ForeignKey(
        SupportConversation,
        on_delete=models.CASCADE,
        related_name="read_states",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="support_read_states",
    )
    last_read_message = models.ForeignKey(
        SupportMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "user"],
                name="unique_support_read_state",
            ),
        ]


class SupportTelegramDelivery(models.Model):
    STATUS_CHOICES = [
        ("queued", "В очереди"),
        ("sent", "Отправлено"),
        ("skipped", "Пропущено"),
        ("error", "Ошибка"),
    ]

    message = models.OneToOneField(
        SupportMessage,
        on_delete=models.CASCADE,
        related_name="telegram_delivery",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default="queued",
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    delivered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"])]


class SubscriptionExpiryNotice(models.Model):
    """Idempotency journal for subscription reminders sent to support chat."""

    subscription = models.ForeignKey(
        "accounts.Subscription",
        on_delete=models.CASCADE,
        related_name="support_expiry_notices",
    )
    organization = models.ForeignKey(
        "workspaces.Organization",
        on_delete=models.CASCADE,
        related_name="subscription_expiry_notices",
    )
    subscription_end = models.DateTimeField()
    days_before = models.PositiveSmallIntegerField(default=5)
    conversation = models.OneToOneField(
        SupportConversation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subscription_expiry_notice",
    )
    message = models.OneToOneField(
        SupportMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subscription_expiry_notice",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "organization", "subscription_end"],
                name="unique_subscription_expiry_notice",
            ),
        ]
        indexes = [
            models.Index(
                fields=["subscription_end", "created_at"],
                name="support_exp_end_created_idx",
            )
        ]
