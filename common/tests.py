from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


class ProductionConfigAuditTests(SimpleTestCase):
    secure_settings = {
        "DEBUG": False,
        "SECRET_KEY": "x" * 64,
        "FIELD_ENCRYPTION_KEYS": ["valid-fernet-key-material-value"],
        "FIELD_ENCRYPTION_KEY": ["valid-fernet-key-material-value"],
        "METRICS_TOKEN": "m" * 32,
        "SENTRY_DSN": "https://public@example.invalid/1",
        "ALLOWED_HOSTS": ["stg.glado.systems"],
        "SECURE_SSL_REDIRECT": True,
        "SESSION_COOKIE_SECURE": True,
        "CSRF_COOKIE_SECURE": True,
        "SECURE_HSTS_SECONDS": 31536000,
        "FRONTEND_URL": "https://stg.glado.systems",
    }

    @override_settings(**secure_settings)
    def test_secure_configuration_passes(self):
        output = StringIO()
        call_command("audit_production_config", require_sentry=True, stdout=output)
        self.assertIn("passed", output.getvalue())

    @override_settings(
        DEBUG=True,
        SECRET_KEY="replace-with-a-secret-key",
        FIELD_ENCRYPTION_KEYS=[],
        FIELD_ENCRYPTION_KEY="",
        METRICS_TOKEN="",
        SENTRY_DSN="",
        ALLOWED_HOSTS=["*"],
        SECURE_SSL_REDIRECT=False,
        SESSION_COOKIE_SECURE=False,
        CSRF_COOKIE_SECURE=False,
        SECURE_HSTS_SECONDS=0,
        FRONTEND_URL="http://localhost:5173",
    )
    def test_insecure_configuration_fails_without_echoing_values(self):
        with self.assertRaises(CommandError) as context:
            call_command("audit_production_config", require_sentry=True)
        message = str(context.exception)
        self.assertIn("DEBUG must be False", message)
        self.assertIn("SENTRY_DSN is required", message)
        self.assertNotIn("replace-with-a-secret-key", message)
