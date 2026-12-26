from urllib.parse import urlparse
import os
import base64
from cryptography.fernet import Fernet

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


PLACEHOLDER_MARKERS = ("replace-with", "changeme", "example.com", "insecure", "secret-key", "simulator", "testing", "test-only")


def looks_placeholder(value):
    normalized = str(value or "").strip().lower()
    return not normalized or any(marker in normalized for marker in PLACEHOLDER_MARKERS)


class Command(BaseCommand):
    help = "Fail when a production deployment is missing mandatory security and monitoring settings."

    def add_arguments(self, parser):
        parser.add_argument("--require-sentry", action="store_true")
        parser.add_argument("--commercial", action="store_true", help="Require verified external launch dependencies too")

    def handle(self, *args, **options):
        failures = []
        if settings.DEBUG:
            failures.append("DEBUG must be False")
        if looks_placeholder(settings.SECRET_KEY) or len(settings.SECRET_KEY) < 40:
            failures.append("SECRET_KEY must be a non-placeholder value of at least 40 characters")
        encryption_keys = getattr(settings, "FIELD_ENCRYPTION_KEYS", []) or [
            getattr(settings, "FIELD_ENCRYPTION_KEY", "")
        ]
        if not encryption_keys or any(looks_placeholder(key) for key in encryption_keys):
            failures.append("FIELD_ENCRYPTION_KEYS must contain valid key material")
        try:
            for key in encryption_keys:
                Fernet(key)
                if len(set(base64.urlsafe_b64decode(key))) < 8:
                    raise ValueError("Known low-entropy fixture")
        except (ValueError, TypeError):
            failures.append("Encryption key format or entropy check failed")
        if os.getenv('WB_SIMULATOR_URL'):
            failures.append("WB simulator must be absent in production")
        if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
            failures.append("Celery eager execution must be disabled")
        if settings.DATABASES['default']['ENGINE'] != 'django.db.backends.postgresql':
            failures.append("Production requires PostgreSQL")
        if 'locmem' in settings.CACHES['default']['BACKEND']:
            failures.append("Production requires shared Redis cache")
        if options['commercial']:
            for name in ('TBANK_SANDBOX_VERIFIED', 'LEGAL_OPERATOR_VERIFIED', 'PD_OPERATOR_NOTICE_VERIFIED',
                         'DATA_LOCALIZATION_VERIFIED', 'DATA_RETENTION_VERIFIED', 'RESTORE_DRILL_VERIFIED',
                         'SMTP_DELIVERY_VERIFIED', 'BACKUP_OFFSITE_VERIFIED'):
                if os.getenv(name) != 'true':
                    failures.append(f"{name} evidence must be verified before commercial launch")
            from accounts.legal import legal_launch_ready
            if not legal_launch_ready():
                failures.append("Actual Russian hosting, email and backup processors must be published in the legal bundle")
            if not getattr(settings, 'PAYMENTS_ENABLED', False):
                failures.append("PAYMENTS_ENABLED must be enabled for commercial launch")
            for name in ('TBANK_TERMINAL_KEY', 'TBANK_PASSWORD', 'TBANK_RECEIPT_TAXATION', 'TBANK_RECEIPT_TAX'):
                if looks_placeholder(getattr(settings, name, '')):
                    failures.append(f"{name} must be configured")
            if not getattr(settings, 'EMAIL_HOST', '') or 'smtp.' not in getattr(settings, 'EMAIL_BACKEND', ''):
                failures.append("A verified SMTP backend is required")
        metrics_token = getattr(settings, "METRICS_TOKEN", "")
        if looks_placeholder(metrics_token) or len(metrics_token) < 24:
            failures.append("METRICS_TOKEN must be a non-placeholder value of at least 24 characters")
        if options["require_sentry"] and not getattr(settings, "SENTRY_DSN", ""):
            failures.append("SENTRY_DSN is required")
        if options["require_sentry"] and not getattr(settings, "ERROR_REPORTING_VERIFIED", False):
            failures.append("Error reporting recipient must be verified before sending diagnostics")
        if "*" in settings.ALLOWED_HOSTS:
            failures.append("ALLOWED_HOSTS must not contain a wildcard")
        for name in ("SECURE_SSL_REDIRECT", "SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE"):
            if not getattr(settings, name, False):
                failures.append(f"{name} must be enabled")
        if getattr(settings, "SECURE_HSTS_SECONDS", 0) < 86400:
            failures.append("SECURE_HSTS_SECONDS must be at least 86400")
        frontend_url = getattr(settings, "FRONTEND_URL", "")
        if urlparse(frontend_url).scheme != "https":
            failures.append("FRONTEND_URL must use HTTPS")

        if failures:
            raise CommandError("Production configuration audit failed:\n- " + "\n- ".join(failures))
        self.stdout.write(self.style.SUCCESS("Production configuration audit passed without exposing secret values."))
