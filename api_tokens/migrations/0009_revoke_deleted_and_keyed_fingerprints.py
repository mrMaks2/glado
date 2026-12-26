import secrets

from django.db import migrations
from django.utils import timezone


def migrate_token_security(apps, schema_editor):
    UserWBToken = apps.get_model("api_tokens", "UserWBToken")
    for token in UserWBToken.objects.all().iterator():
        if token.deleted_at is not None:
            replacement = secrets.token_urlsafe(48)
            token.wb_api_token = replacement
            token.token_hash = _fingerprint(replacement)
            token.token_name = f"__revoked__{token.pk}"
            token.is_active = False
            token.token_permissions = []
            token.token_read_only = True
            token.token_type = "unknown"
            token.token_expires_at = timezone.now()
            token.last_auth_error = "Токен отозван и очищен"
            token.save(
                update_fields=[
                    "wb_api_token",
                    "token_hash",
                    "token_name",
                    "is_active",
                    "token_permissions",
                    "token_read_only",
                    "token_type",
                    "token_expires_at",
                    "last_auth_error",
                ]
            )
        else:
            token.token_hash = _fingerprint(token.wb_api_token)
            token.save(update_fields=["token_hash"])


def _fingerprint(value):
    from api_tokens.security import token_fingerprint

    return token_fingerprint(value)


class Migration(migrations.Migration):
    dependencies = [("api_tokens", "0008_alter_userwbtoken_token_type")]

    operations = [migrations.RunPython(migrate_token_security, migrations.RunPython.noop)]
