from django.db import migrations, models
from django.conf import settings

class Migration(migrations.Migration):
    dependencies = [
        ('accounts', 'previous_migration'),
    ]

    operations = [
        migrations.AlterField(
            model_name='trafficsource',
            name='user',
            field=models.ForeignKey(blank=True, null=True, on_delete=models.CASCADE, related_name='traffic_sources', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='trafficsource',
            name='visitor_id',
            field=models.CharField(blank=True, db_index=True, max_length=36, null=True),
        ),
        migrations.AlterUniqueTogether(
            name='trafficsource',
            unique_together=set(),
        ),
    ]