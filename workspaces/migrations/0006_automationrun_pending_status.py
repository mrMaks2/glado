from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("workspaces", "0005_workspaceinvitation")]

    operations = [
        migrations.AlterField(
            model_name="automationrun",
            name="status",
            field=models.CharField(
                choices=[
                    ("preview", "Предпросмотр"),
                    ("confirmation_required", "Нужно подтверждение"),
                    ("pending", "Ожидает подтверждения WB"),
                    ("applied", "Применено"),
                    ("blocked", "Заблокировано"),
                    ("rolled_back", "Откачено"),
                    ("error", "Ошибка"),
                ],
                max_length=32,
            ),
        )
    ]
