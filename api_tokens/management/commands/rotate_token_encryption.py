"""Rotate stored ciphertext directly; never let a field silently accept plaintext."""

import hmac

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint


class Command(BaseCommand):
    help = "Validate or atomically rotate all WB tokens, including deleted records."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true")
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--verify-primary", action="store_true")
        parser.add_argument("--database", default="default", choices=connections)
        parser.add_argument("--expect-database")
        parser.add_argument("--acknowledge-maintenance", action="store_true")

    def handle(self, *args, **options):
        alias = options["database"]
        connection = connections[alias]
        apply = options["apply"]
        if apply and (
            not options["acknowledge_maintenance"]
            or options["expect_database"] != str(connection.settings_dict["NAME"])
        ):
            raise CommandError(
                "Apply requires stopped writers, --acknowledge-maintenance and "
                "--expect-database matching the selected database."
            )
        keys = settings.FIELD_ENCRYPTION_KEY
        keys = list(keys) if isinstance(keys, (list, tuple)) else [keys]
        if not options["verify_primary"] and len(keys) < 2:
            raise CommandError("Configure a new primary key followed by old keys first.")
        try:
            if len(set(keys)) != len(keys):
                raise ValueError("duplicate key")
            crypters = [Fernet(key) for key in keys]
            ring = MultiFernet(crypters)
        except (ValueError, TypeError):
            raise CommandError("Invalid encryption key ring; values are not logged.") from None

        meta = UserWBToken._meta
        quote = connection.ops.quote_name
        table = quote(meta.db_table)
        pk = quote(meta.pk.column)
        column = quote(meta.get_field("wb_api_token").column)
        digest_column = quote(meta.get_field("token_hash").column)
        lock = (
            " " + connection.ops.for_update_sql()
            if apply and connection.features.has_select_for_update else ""
        )
        checked = changed = primary = 0
        last_id = -1
        # A later corrupt row rolls back every earlier update. Batches bound memory,
        # not transaction scope. Stop web/worker/beat writers before applying.
        with transaction.atomic(using=alias):
            while True:
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"SELECT {pk}, {column}, {digest_column} FROM {table} "
                        f"WHERE {pk} > %s ORDER BY {pk} LIMIT 500{lock}", [last_id]
                    )
                    rows = cursor.fetchall()
                if not rows:
                    break
                for row_id, ciphertext, expected_digest in rows:
                    try:
                        encoded = ciphertext.encode("ascii")
                        plaintext = ring.decrypt(encoded)
                        if not expected_digest or not hmac.compare_digest(
                            token_fingerprint(plaintext.decode("utf-8")), expected_digest
                        ):
                            raise InvalidToken
                        try:
                            crypters[0].decrypt(encoded)
                            primary += 1
                            replacement = None
                        except InvalidToken:
                            replacement = ring.rotate(encoded).decode("ascii")
                    except (InvalidToken, AttributeError, UnicodeError, TypeError):
                        raise CommandError(
                            "Ciphertext or token hash validation failed; all changes rolled back. "
                            "No token values or record identifiers are logged."
                        ) from None
                    checked += 1
                    if replacement is not None:
                        if options["verify_primary"]:
                            raise CommandError("Some records still require an old key.")
                        changed += 1
                        if apply:
                            with connection.cursor() as cursor:
                                cursor.execute(
                                    f"UPDATE {table} SET {column} = %s WHERE {pk} = %s",
                                    [replacement, row_id],
                                )
                    last_id = row_id
        mode = "applied" if apply else "primary verified" if options["verify_primary"] else "dry-run"
        self.stdout.write(
            f"{mode}: checked={checked}, already_primary={primary}, "
            f"{'changed' if apply else 'would_change'}={changed}"
        )
