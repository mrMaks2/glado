from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api_tokens", "0003_userwbtoken_has_jem"),
    ]

    operations = [
        migrations.AddField(
            model_name="userwbtoken",
            name="seller_id",
            field=models.CharField(blank=True, db_index=True, default="", max_length=64, verbose_name="WB seller ID"),
        ),
    ]
