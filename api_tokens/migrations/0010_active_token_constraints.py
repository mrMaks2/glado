from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("api_tokens", "0009_revoke_deleted_and_keyed_fingerprints")]

    operations = [
        migrations.AlterUniqueTogether(
            name="userwbtoken",
            unique_together=set(),
        ),
        migrations.AlterField(
            model_name="userwbtoken",
            name="token_hash",
            field=models.CharField(max_length=64, verbose_name="Хэш токена"),
        ),
        migrations.AddConstraint(
            model_name="userwbtoken",
            constraint=models.UniqueConstraint(
                condition=Q(deleted_at__isnull=True),
                fields=("user", "token_name"),
                name="unique_active_wb_token_name",
            ),
        ),
        migrations.AddConstraint(
            model_name="userwbtoken",
            constraint=models.UniqueConstraint(
                condition=Q(deleted_at__isnull=True),
                fields=("token_hash",),
                name="unique_active_wb_token_hash",
            ),
        ),
    ]
