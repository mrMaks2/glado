from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


PLACEHOLDER_MARKERS = ("replace-with", "changeme", "example.com", "insecure", "secret-key")


def looks_placeholder(value):
    normalized = str(value or "").strip().lower()
    return not normalized or any(marker in normalized for marker in PLACEHOLDER_MARKERS)


class Command(BaseCommand):
    help = "Fail when a production deployment is missing mandatory security and monitoring settings."

    def add_arguments(self, parser):
        parser.add_argument("--require-sentry", action="store_true")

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
        metrics_token = getattr(settings, "METRICS_TOKEN", "")
        if looks_placeholder(metrics_token) or len(metrics_token) < 24:
            failures.append("METRICS_TOKEN must be a non-placeholder value of at least 24 characters")
        if options["require_sentry"] and not getattr(settings, "SENTRY_DSN", ""):
            failures.append("SENTRY_DSN is required")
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
