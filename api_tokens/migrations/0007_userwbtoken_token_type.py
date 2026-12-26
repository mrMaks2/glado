import base64
import json

from django.db import migrations, models


TOKEN_TYPES = {1: "basic", 2: "test", 3: "personal", 4: "service"}


def detect_token_type(token_value):
    try:
        value = str(token_value or "").strip()
        if value.lower().startswith("bearer "):
            value = value[7:].strip()
        payload_part = value.split(".")[1]
        payload_part += "=" * (-len(payload_part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_part.encode("utf-8")).decode("utf-8"))
        return TOKEN_TYPES.get(payload.get("acc"), "unknown")
    except (IndexError, TypeError, ValueError, UnicodeDecodeError):
        return "unknown"


def populate_token_types(apps, schema_editor):
    UserWBToken = apps.get_model("api_tokens", "UserWBToken")
    for token in UserWBToken.objects.all().only("id", "wb_api_token").iterator(chunk_size=100):
        UserWBToken.objects.filter(pk=token.pk).update(
            token_type=detect_token_type(token.wb_api_token)
        )


class Migration(migrations.Migration):

    dependencies = [
        ("api_tokens", "0006_userwbtoken_connection_method_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="userwbtoken",
            name="token_type",
            field=models.CharField(
                choices=[
                    ("basic", "Basic Token"),
                    ("test", "Test Token"),
                    ("personal", "Personal Token"),
                    ("service", "Service Token"),
                    ("unknown", "Не определён"),
                ],
                db_index=True,
                default="unknown",
                max_length=16,
                verbose_name="Тип WB API токена",
            ),
        ),
        migrations.RunPython(populate_token_types, migrations.RunPython.noop),
    ]
