from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("promotion_tools", "0002_autobidder_safety")]

    operations = [
        migrations.AddField(model_name="autobidderrule", name="use_wb_recommendations", field=models.BooleanField(default=True)),
        migrations.AddField(model_name="autobidderrule", name="attribution_days", field=models.PositiveSmallIntegerField(default=7)),
        migrations.AddField(model_name="autobidderrule", name="cooldown_minutes", field=models.PositiveIntegerField(default=180)),
        migrations.AddField(model_name="autobidderrule", name="min_views", field=models.PositiveIntegerField(default=500)),
        migrations.AddField(model_name="autobidderrule", name="min_clicks", field=models.PositiveIntegerField(default=10)),
        migrations.AddField(model_name="autobidderrule", name="min_spend", field=models.DecimalField(decimal_places=2, default=Decimal("100.00"), max_digits=12)),
        migrations.AddField(model_name="autobidderrule", name="last_applied_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="autobidderrule", name="last_snapshot_key", field=models.CharField(blank=True, default="", max_length=64)),
        migrations.AlterField(
            model_name="autobidderlog",
            name="status",
            field=models.CharField(
                choices=[
                    ("preview", "Preview"),
                    ("planned", "Planned"),
                    ("sent", "Sent"),
                    ("processing", "Verification pending"),
                    ("applied", "Applied"),
                    ("rejected", "Rejected"),
                    ("budget_paused", "Budget paused"),
                    ("blocked", "Blocked"),
                    ("skipped", "Skipped"),
                    ("error", "Error"),
                ],
                default="planned",
                max_length=20,
            ),
        ),
    ]
