from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("statistics_app", "0008_funnel_day_cursor")]
    operations = [
        migrations.AddIndex("statics", models.Index(fields=["token", "article_number_WB", "-date"],
                                                   name="stats_token_sku_latest")),
        migrations.AddIndex("statics", models.Index(fields=["token", "date"], name="stats_token_period")),
    ]
