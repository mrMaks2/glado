import ab_tests.models
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ab_tests", "0002_use_single_token"),
    ]

    operations = [
        migrations.AddField(
            model_name="abtestvariant",
            name="source_file",
            field=models.FileField(
                blank=True,
                max_length=500,
                upload_to=ab_tests.models.ab_test_variant_upload_to,
            ),
        ),
        migrations.AddField(
            model_name="abtestvariant",
            name="original_filename",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="abtestvariant",
            name="content_type",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name="abtestvariant",
            name="file_size",
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name="abtestvariant",
            name="source_url",
            field=models.URLField(blank=True, default="", max_length=2000),
        ),
    ]
