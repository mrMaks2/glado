from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0011_subscription_auto_renew_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="pending_email",
            field=models.EmailField(blank=True, default="", max_length=254, verbose_name="Новый email ожидает подтверждения"),
        ),
    ]
