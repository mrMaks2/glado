from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("search_tools", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="seotrackingrule",
            name="region_name",
            field=models.CharField(default="Москва", max_length=120),
        ),
        migrations.AddField(
            model_name="seotrackingrule",
            name="destination",
            field=models.CharField(default="-1257786", max_length=40),
        ),
        migrations.AddField(
            model_name="seotrackingrule",
            name="last_status",
            field=models.CharField(default="idle", max_length=24),
        ),
        migrations.AddField(
            model_name="seotrackingrule",
            name="last_error",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="seotrackingsnapshot",
            name="region_name",
            field=models.CharField(default="Москва", max_length=120),
        ),
        migrations.AddField(
            model_name="seotrackingsnapshot",
            name="destination",
            field=models.CharField(default="-1257786", max_length=40),
        ),
    ]
