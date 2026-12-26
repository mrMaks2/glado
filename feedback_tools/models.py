from django.db import models

from accounts.models import User
from api_tokens.models import UserWBToken


class AutoReplyRule(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auto_reply_rules")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="auto_reply_rules")
    name = models.CharField(max_length=120, default="Правило автоответов")
    is_enabled = models.BooleanField(default=False)
    ratings = models.JSONField(default=list, verbose_name="Рейтинги для ответа")
    only_unanswered = models.BooleanField(default=True)
    daily_limit = models.PositiveIntegerField(default=30)
    common_pool = models.JSONField(default=list, verbose_name="Общий пул ответов")
    article_pools = models.JSONField(default=dict, verbose_name="Пулы по артикулам")
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "token")
        indexes = [models.Index(fields=["user", "token", "is_enabled"])]
        verbose_name = "Правило автоответов"
        verbose_name_plural = "Правила автоответов"

    def __str__(self):
        return f"{self.user}: {self.token} ({'on' if self.is_enabled else 'off'})"


class FeedbackReplyLog(models.Model):
    STATUS_CHOICES = [
        ("preview", "Предпросмотр"),
        ("sent", "Отправлен"),
        ("skipped", "Пропущен"),
        ("error", "Ошибка"),
        ("manual_review", "Требует ручного разбора"),
        ("sending", "Отправка, требуется сверка при сбое"),
        ("unknown", "Результат не подтверждён"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="feedback_reply_logs")
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name="feedback_reply_logs")
    rule = models.ForeignKey(AutoReplyRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    feedback_id = models.CharField(max_length=120)
    nm_id = models.CharField(max_length=100, blank=True)
    rating = models.PositiveSmallIntegerField(default=0)
    response_text = models.TextField(blank=True)
    source_fingerprint = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="sent")
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["token", "feedback_id"], condition=models.Q(status__in=["sending", "unknown"]),
            name="unique_pending_feedback_reply",
        )]
        indexes = [
            models.Index(fields=["user", "token", "created_at"]),
            models.Index(fields=["feedback_id"]),
        ]
        verbose_name = "Лог автоответа"
        verbose_name_plural = "Логи автоответов"

    def __str__(self):
        return f"{self.feedback_id}: {self.status}"
