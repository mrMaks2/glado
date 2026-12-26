from io import StringIO

from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings

from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint


class EncryptionRotationTests(TestCase):
    def setUp(self):
        self.old = Fernet.generate_key()
        self.new = Fernet.generate_key()
        self.user = User.objects.create_user(username="rotation-fixture")
        self.token = UserWBToken.objects.create(user=self.user, wb_api_token="synthetic-test-token")
        self.old_ciphertext = Fernet(self.old).encrypt(b"synthetic-test-token").decode()
        self.write_raw(self.old_ciphertext)

    def write_raw(self, ciphertext):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE api_tokens_userwbtoken SET wb_api_token=%s WHERE id=%s",
                [ciphertext, self.token.pk],
            )

    def read_raw(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT wb_api_token FROM api_tokens_userwbtoken WHERE id=%s", [self.token.pk])
            return cursor.fetchone()[0]

    def run_rotation(self, *args, **kwargs):
        output = StringIO()
        with override_settings(FIELD_ENCRYPTION_KEY=[self.new, self.old]):
            call_command("rotate_token_encryption", *args, stdout=output, **kwargs)
        self.assertNotIn("synthetic-test-token", output.getvalue())
        return output.getvalue()

    def apply(self):
        return self.run_rotation(
            "--apply", "--acknowledge-maintenance",
            "--expect-database", str(connection.settings_dict["NAME"]),
        )

    def test_default_and_explicit_dry_run_do_not_write(self):
        self.assertIn("would_change=1", self.run_rotation())
        self.run_rotation("--dry-run")
        self.assertEqual(self.read_raw(), self.old_ciphertext)

    def test_apply_requires_maintenance_and_exact_database(self):
        with self.assertRaises(CommandError):
            self.run_rotation("--apply")
        with self.assertRaises(CommandError):
            self.run_rotation("--apply", "--acknowledge-maintenance", "--expect-database", "wrong-database")
        self.assertEqual(self.read_raw(), self.old_ciphertext)

    def test_rotation_preserves_hash_and_can_remove_old_key(self):
        self.assertIn("changed=1", self.apply())
        self.assertEqual(Fernet(self.new).decrypt(self.read_raw().encode()), b"synthetic-test-token")
        self.assertEqual(
            UserWBToken.objects.values_list("token_hash", flat=True).get(pk=self.token.pk),
            token_fingerprint("synthetic-test-token"),
        )
        with override_settings(FIELD_ENCRYPTION_KEY=self.new):
            call_command("rotate_token_encryption", "--verify-primary", stdout=StringIO())
        self.assertIn("changed=0", self.apply())

    def test_primary_verification_rejects_old_ciphertext(self):
        with self.assertRaisesMessage(CommandError, "old key"):
            self.run_rotation("--verify-primary")

    def test_plaintext_is_rejected(self):
        self.write_raw("synthetic-test-token")
        with self.assertRaisesMessage(CommandError, "rolled back"):
            self.apply()
        self.assertEqual(self.read_raw(), "synthetic-test-token")

    def test_invalid_hash_is_rejected(self):
        UserWBToken.objects.filter(pk=self.token.pk).update(token_hash="0" * 64)
        with self.assertRaises(CommandError):
            self.apply()

    def test_later_corrupt_row_rolls_back_earlier_rotation_including_deleted(self):
        from django.utils import timezone
        # bulk_create avoids the unrelated single-cabinet free-account cap.
        UserWBToken.objects.bulk_create([
            UserWBToken(user=self.user, token_name="deleted", wb_api_token="other", token_hash="1" * 64,
                        deleted_at=timezone.now(), is_active=False)
        ])
        with self.assertRaises(CommandError):
            self.apply()
        self.assertEqual(self.read_raw(), self.old_ciphertext)
