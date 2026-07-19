import hashlib

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api_tokens.models import UserWBToken


class Command(BaseCommand):
    help = (
        "Re-encrypt WB tokens with the first FIELD_ENCRYPTION_KEYS key. "
        "Configure the new key first and old keys after it."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Persist the rotation; without it only validates decryption")

    def handle(self, *args, **options):
        keys = settings.FIELD_ENCRYPTION_KEY
        if not isinstance(keys, (list, tuple)) or len(keys) < 2:
            raise CommandError(
                "Set FIELD_ENCRYPTION_KEYS=new_key,old_key before rotation. "
                "Keep the old key until this command completes."
            )

        checked = 0
        rotated = 0
        with transaction.atomic():
            for token in UserWBToken.objects.select_for_update().only("id", "wb_api_token", "token_hash").iterator():
                checked += 1
                plaintext = token.wb_api_token
                digest = hashlib.sha256(plaintext.encode()).hexdigest()
                if token.token_hash and digest != token.token_hash:
                    raise CommandError(f"Token hash mismatch for record {token.pk}; rotation aborted")
                if options["apply"]:
                    token.wb_api_token = plaintext
                    token.save(update_fields=["wb_api_token", "updated_at"])
                    rotated += 1
            if not options["apply"]:
                transaction.set_rollback(True)

        mode = "rotated" if options["apply"] else "validated (dry-run)"
        self.stdout.write(self.style.SUCCESS(f"{checked} token records {mode}; changed={rotated}"))
        if options["apply"]:
            self.stdout.write("After verification, remove old keys from FIELD_ENCRYPTION_KEYS and redeploy all processes together.")
