from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("product_cards", "0002_productcardmediaversion"),
    ]

    operations = [
        migrations.AddField(
            model_name="productcardmediaversion",
            name="media_type",
            field=models.CharField(
                choices=[("photo", "Фотография"), ("video", "Видео")],
                db_index=True,
                default="photo",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="productcardmediaversion",
            name="source_url",
            field=models.CharField(blank=True, default="", max_length=2048),
        ),
    ]
