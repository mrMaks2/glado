from decimal import Decimal

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("price_tools", "0002_article_rules_remove_rounding")]

    operations = [
        migrations.AlterField(
            model_name="repricerarticlerule",
            name="is_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="repricerarticlerule",
            name="include_ad_cost",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="repricerarticlerule",
            name="minimum_profit",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12),
        ),
        migrations.CreateModel(
            name="RepricerUpload",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("external_id", models.CharField(blank=True, db_index=True, default="", max_length=100)),
                ("status", models.CharField(choices=[("pending", "Ожидает WB"), ("processing", "Проверяется WB"), ("applied", "Применено"), ("partial", "Применено частично"), ("failed", "Ошибка"), ("quarantine", "Карантин WB")], db_index=True, default="pending", max_length=24)),
                ("payload", models.JSONField(blank=True, default=dict)),
                ("decisions", models.JSONField(blank=True, default=list)),
                ("response", models.JSONField(blank=True, default=dict)),
                ("automation_run_ids", models.JSONField(blank=True, default=list)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("error", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("rule", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="uploads", to="price_tools.repricerrule")),
                ("token", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="repricer_uploads", to="api_tokens.userwbtoken")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="repricer_uploads", to="accounts.user")),
            ],
        ),
        migrations.AddIndex(
            model_name="repricerupload",
            index=models.Index(fields=["token", "status", "created_at"], name="price_tools_token_i_b1eceb_idx"),
        ),
        migrations.AddIndex(
            model_name="repricerupload",
            index=models.Index(fields=["rule", "created_at"], name="price_tools_rule_id_b7b89f_idx"),
        ),
        migrations.AddField(
            model_name="repricerlog",
            name="upload",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="logs", to="price_tools.repricerupload"),
        ),
        migrations.AlterField(
            model_name="repricerlog",
            name="status",
            field=models.CharField(choices=[("preview", "Предпросмотр"), ("sent", "Отправлено"), ("processing", "Проверяется WB"), ("applied", "Применено"), ("rejected", "Отклонено WB"), ("quarantine", "Карантин WB"), ("skipped", "Пропущено"), ("error", "Ошибка")], default="preview", max_length=20),
        ),
    ]
