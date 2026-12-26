# Generated manually for GlaDO feedback tools.

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("accounts", "0008_alter_user_options_and_more"),
        ("api_tokens", "0003_userwbtoken_has_jem"),
    ]

    operations = [
        migrations.CreateModel(
            name="AutoReplyRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(default="Правило автоответов", max_length=120)),
                ("is_enabled", models.BooleanField(default=False)),
                ("ratings", models.JSONField(default=list, verbose_name="Рейтинги для ответа")),
                ("only_unanswered", models.BooleanField(default=True)),
                ("daily_limit", models.PositiveIntegerField(default=30)),
                ("common_pool", models.JSONField(default=list, verbose_name="Общий пул ответов")),
                ("article_pools", models.JSONField(default=dict, verbose_name="Пулы по артикулам")),
                ("last_run_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("token", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="auto_reply_rules", to="api_tokens.userwbtoken")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="auto_reply_rules", to="accounts.user")),
            ],
            options={
                "verbose_name": "Правило автоответов",
                "verbose_name_plural": "Правила автоответов",
                "unique_together": {("user", "token")},
            },
        ),
        migrations.CreateModel(
            name="FeedbackReplyLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("feedback_id", models.CharField(max_length=120)),
                ("nm_id", models.CharField(blank=True, max_length=100)),
                ("rating", models.PositiveSmallIntegerField(default=0)),
                ("response_text", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("preview", "Предпросмотр"), ("sent", "Отправлен"), ("skipped", "Пропущен"), ("error", "Ошибка")], default="sent", max_length=20)),
                ("error", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("rule", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="logs", to="feedback_tools.autoreplyrule")),
                ("token", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="feedback_reply_logs", to="api_tokens.userwbtoken")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="feedback_reply_logs", to="accounts.user")),
            ],
            options={
                "verbose_name": "Лог автоответа",
                "verbose_name_plural": "Логи автоответов",
            },
        ),
        migrations.AddIndex(
            model_name="autoreplyrule",
            index=models.Index(fields=["user", "token", "is_enabled"], name="feedback_to_user_id_c1f02f_idx"),
        ),
        migrations.AddIndex(
            model_name="feedbackreplylog",
            index=models.Index(fields=["user", "token", "created_at"], name="feedback_to_user_id_5fad83_idx"),
        ),
        migrations.AddIndex(
            model_name="feedbackreplylog",
            index=models.Index(fields=["feedback_id"], name="feedback_to_feedbac_d299bf_idx"),
        ),
    ]
