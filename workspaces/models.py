from django.conf import settings
from django.db import models


class Organization(models.Model):
    name = models.CharField(max_length=180)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="owned_organizations")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Workspace(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="workspaces")
    name = models.CharField(max_length=180)
    slug = models.SlugField(max_length=180)
    timezone = models.CharField(max_length=64, default="Europe/Moscow")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "slug"], name="unique_workspace_slug_per_org"),
        ]

    def __str__(self):
        return self.name


class Membership(models.Model):
    ROLE_CHOICES = [
        ("owner", "Владелец"),
        ("admin", "Администратор"),
        ("analyst", "Аналитик"),
        ("ads_manager", "Менеджер рекламы"),
        ("price_manager", "Менеджер цен"),
        ("content_manager", "Контент-менеджер"),
        ("viewer", "Только просмотр"),
    ]

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workspace_memberships")
    role = models.CharField(max_length=32, choices=ROLE_CHOICES, default="viewer")
    is_active = models.BooleanField(default=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="workspace_invitations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "user"], name="unique_workspace_membership"),
        ]
        indexes = [models.Index(fields=["user", "is_active"])]


class WorkspaceInvitation(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField(max_length=254)
    role = models.CharField(max_length=32, choices=Membership.ROLE_CHOICES, default="viewer")
    is_active = models.BooleanField(default=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sent_workspace_invitations",
    )
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_workspace_invitations",
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "email"], name="unique_workspace_invitation_email"),
        ]
        indexes = [models.Index(fields=["email", "is_active"])]

    def save(self, *args, **kwargs):
        self.email = str(self.email or "").strip().lower()
        super().save(*args, **kwargs)


class AuditEvent(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="audit_events")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    action = models.CharField(max_length=120, db_index=True)
    entity_type = models.CharField(max_length=80, db_index=True)
    entity_id = models.CharField(max_length=100, blank=True, default="")
    reason = models.TextField(blank=True, default="")
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["workspace", "created_at"])]


class WorkspaceTask(models.Model):
    STATUS_CHOICES = [
        ("new", "Новая"),
        ("in_progress", "В работе"),
        ("done", "Выполнена"),
        ("canceled", "Отменена"),
    ]
    PRIORITY_CHOICES = [
        ("low", "Низкий"),
        ("normal", "Обычный"),
        ("high", "Высокий"),
        ("critical", "Срочный"),
    ]

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="new", db_index=True)
    priority = models.CharField(max_length=16, choices=PRIORITY_CHOICES, default="normal", db_index=True)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_workspace_tasks",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_workspace_tasks",
    )
    due_date = models.DateField(null=True, blank=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["status", "due_date", "-updated_at"]
        indexes = [models.Index(fields=["workspace", "status", "due_date"])]


class Notification(models.Model):
    SEVERITY_CHOICES = [
        ("info", "Информация"),
        ("warning", "Внимание"),
        ("critical", "Критично"),
    ]
    STATUS_CHOICES = [("new", "Новое"), ("read", "Прочитано"), ("resolved", "Решено")]

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="notifications")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    kind = models.CharField(max_length=80, db_index=True)
    title = models.CharField(max_length=255)
    message = models.TextField()
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default="info")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="new", db_index=True)
    action_url = models.CharField(max_length=500, blank=True, default="")
    channels = models.JSONField(default=list, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["workspace", "status", "created_at"])]


class NotificationDelivery(models.Model):
    CHANNEL_CHOICES = [("email", "Email"), ("telegram", "Telegram")]
    STATUS_CHOICES = [
        ("queued", "В очереди"),
        ("sent", "Отправлено"),
        ("skipped", "Пропущено"),
        ("error", "Ошибка"),
    ]

    notification = models.ForeignKey(Notification, on_delete=models.CASCADE, related_name="deliveries")
    channel = models.CharField(max_length=16, choices=CHANNEL_CHOICES)
    destination = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="queued", db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    delivered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["notification", "channel"],
                name="unique_notification_delivery_channel",
            ),
        ]
        indexes = [models.Index(fields=["status", "created_at"])]


class AutomationPolicy(models.Model):
    TYPE_CHOICES = [
        ("repricer", "Репрайсер"),
        ("autobidder", "Автобиддер"),
        ("auto_reply", "Автоответы"),
    ]

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="automation_policies")
    cabinet = models.ForeignKey("catalog.MarketplaceCabinet", on_delete=models.CASCADE, related_name="automation_policies")
    automation_type = models.CharField(max_length=24, choices=TYPE_CHOICES)
    kill_switch = models.BooleanField(default=True)
    dry_run_by_default = models.BooleanField(default=True)
    min_value = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    max_value = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    max_step_percent = models.DecimalField(max_digits=6, decimal_places=2, default=10)
    max_daily_change_percent = models.DecimalField(max_digits=6, decimal_places=2, default=20)
    daily_budget = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    schedule = models.JSONField(default=dict, blank=True)
    anomaly_threshold_percent = models.DecimalField(max_digits=6, decimal_places=2, default=30)
    confirmation_threshold_percent = models.DecimalField(max_digits=6, decimal_places=2, default=15)
    notification_channels = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_automation_policies",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "cabinet", "automation_type"],
                name="unique_automation_policy",
            ),
        ]


class AutomationRun(models.Model):
    STATUS_CHOICES = [
        ("preview", "Предпросмотр"),
        ("confirmation_required", "Нужно подтверждение"),
        ("pending", "Ожидает подтверждения WB"),
        ("applied", "Применено"),
        ("blocked", "Заблокировано"),
        ("rolled_back", "Откачено"),
        ("error", "Ошибка"),
    ]

    policy = models.ForeignKey(AutomationPolicy, on_delete=models.CASCADE, related_name="runs")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="automation_runs",
    )
    entity_id = models.CharField(max_length=100, blank=True, default="", db_index=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, choices=STATUS_CHOICES)
    request_id = models.CharField(max_length=64, blank=True, default="")
    can_rollback = models.BooleanField(default=False)
    rollback_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="rollbacks")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["policy", "created_at"])]
