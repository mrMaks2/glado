# Generated manually for GlaDO finance snapshots.

import decimal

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
            name="FinanceReportRow",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("report_date", models.DateField(verbose_name="Дата отчета")),
                ("article_number", models.CharField(max_length=100, verbose_name="Артикул WB")),
                ("supplier_article", models.CharField(blank=True, max_length=160, verbose_name="Артикул продавца")),
                ("product_name", models.CharField(blank=True, max_length=255, verbose_name="Название товара")),
                ("revenue", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Выручка")),
                ("buyouts", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Выкупы")),
                ("orders", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=12, verbose_name="Количество")),
                ("commission", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Комиссия")),
                ("logistics", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Логистика")),
                ("storage", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Хранение")),
                ("penalties", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Штрафы и удержания")),
                ("ad_cost", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="Реклама")),
                ("payout", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14, verbose_name="К выплате")),
                ("raw_payload", models.JSONField(blank=True, default=dict, verbose_name="Сырые данные WB")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("token", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="finance_report_rows", to="api_tokens.userwbtoken")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="finance_report_rows", to="accounts.user")),
            ],
            options={
                "verbose_name": "Финансовая строка WB",
                "verbose_name_plural": "Финансовые строки WB",
                "unique_together": {("user", "token", "report_date", "article_number")},
            },
        ),
        migrations.AddIndex(
            model_name="financereportrow",
            index=models.Index(fields=["user", "token", "report_date"], name="finance_too_user_id_160fd0_idx"),
        ),
        migrations.AddIndex(
            model_name="financereportrow",
            index=models.Index(fields=["article_number", "report_date"], name="finance_too_article_e22243_idx"),
        ),
    ]
