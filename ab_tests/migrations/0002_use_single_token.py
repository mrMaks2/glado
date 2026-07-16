import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ab_tests", "0001_initial"),
    ]

    operations = [
        migrations.RenameField(
            model_name="abtest",
            old_name="content_token",
            new_name="token",
        ),
        migrations.AlterField(
            model_name="abtest",
            name="token",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="ab_image_tests",
                to="api_tokens.userwbtoken",
            ),
        ),
        migrations.RemoveField(
            model_name="abtest",
            name="promotion_token",
        ),
    ]
