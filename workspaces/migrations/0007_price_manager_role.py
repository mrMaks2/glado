from django.db import migrations, models


ROLE_CHOICES = [
    ("owner", "Владелец"),
    ("admin", "Администратор"),
    ("analyst", "Аналитик"),
    ("ads_manager", "Менеджер рекламы"),
    ("price_manager", "Менеджер цен"),
    ("content_manager", "Контент-менеджер"),
    ("viewer", "Только просмотр"),
]


class Migration(migrations.Migration):
    dependencies = [("workspaces", "0006_automationrun_pending_status")]

    operations = [
        migrations.AlterField(
            model_name="membership",
            name="role",
            field=models.CharField(choices=ROLE_CHOICES, default="viewer", max_length=32),
        ),
        migrations.AlterField(
            model_name="workspaceinvitation",
            name="role",
            field=models.CharField(choices=ROLE_CHOICES, default="viewer", max_length=32),
        ),
    ]
