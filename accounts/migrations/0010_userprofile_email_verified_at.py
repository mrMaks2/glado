from django.db import migrations, models
from django.utils import timezone


def mark_existing_active_emails_verified(apps, schema_editor):
    UserProfile = apps.get_model("accounts", "UserProfile")
    UserProfile.objects.filter(
        user__is_active=True,
    ).exclude(
        user__email="",
    ).update(email_verified_at=timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_trafficsource_human_classification"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="email_verified_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Email подтверждён"),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="email_verification_pending",
            field=models.BooleanField(default=False, verbose_name="Ожидает подтверждения email"),
        ),
        migrations.RunPython(mark_existing_active_emails_verified, migrations.RunPython.noop),
    ]
