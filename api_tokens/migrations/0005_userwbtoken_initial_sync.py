from django.db import migrations, models


def mark_existing_tokens_as_synchronized(apps, schema_editor):
    UserWBToken = apps.get_model("api_tokens", "UserWBToken")
    UserWBToken.objects.all().update(
        articles_synced_at=models.F("updated_at"),
        initial_sync_status="completed",
        initial_sync_completed_at=models.F("updated_at"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("api_tokens", "0004_userwbtoken_seller_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="userwbtoken",
            name="articles_synced_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Дата синхронизации товаров"),
        ),
        migrations.AddField(
            model_name="userwbtoken",
            name="initial_sync_completed_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Завершение первичной синхронизации"),
        ),
        migrations.AddField(
            model_name="userwbtoken",
            name="initial_sync_error",
            field=models.TextField(blank=True, default="", verbose_name="Ошибка первичной синхронизации"),
        ),
        migrations.AddField(
            model_name="userwbtoken",
            name="initial_sync_started_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Начало первичной синхронизации"),
        ),
        migrations.AddField(
            model_name="userwbtoken",
            name="initial_sync_status",
            field=models.CharField(
                choices=[
                    ("pending", "Ожидает"),
                    ("running", "Выполняется"),
                    ("completed", "Завершена"),
                    ("failed", "Ошибка"),
                ],
                db_index=True,
                default="pending",
                max_length=16,
                verbose_name="Статус первичной синхронизации",
            ),
        ),
        migrations.AddField(
            model_name="userwbtoken",
            name="initial_sync_task_id",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="ID задачи первичной синхронизации"),
        ),
        migrations.RunPython(mark_existing_tokens_as_synchronized, migrations.RunPython.noop),
    ]
