"""Local-only profile for the official WB test API."""
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

if os.getenv("GLADO_PRODUCTION") == "1" or os.getenv("WB_SIMULATOR_URL"):
    raise ImproperlyConfigured("Use a separate local process for the WB sandbox.")

if not Path(__file__).with_name("empty.env").is_file():
    raise ImproperlyConfigured("Missing sandbox environment file.")

_home = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / "GlaDO" / "WBSandbox"
_home.mkdir(mode=0o700, parents=True, exist_ok=True)
_key = _home / "local.keys"
try:
    with _key.open("x", encoding="ascii") as f:
        _key.chmod(0o600)
        f.write(secrets.token_urlsafe(64) + "\n" + Fernet.generate_key().decode("ascii"))
except FileExistsError:
    pass
_secret, _field_key = _key.read_text("ascii").splitlines()
os.environ.update({
    "DJANGO_ENV_FILE": str(Path(__file__).with_name("empty.env")),
    "USE_SQLITE_DATABASE": "true", "SQLITE_DATABASE_NAME": str(_home / "sandbox.sqlite3"),
    "SECRET_KEY": _secret, "FIELD_ENCRYPTION_KEY": _field_key, "FIELD_ENCRYPTION_KEYS": "",
    "USE_LOCMEM_CACHE": "true", "S3_ENABLED": "false", "SENTRY_DSN": "", "DEBUG": "false",
    "ALLOWED_HOSTS": "localhost,127.0.0.1,testserver", "MONITORING_ALLOWED_HOSTS": "",
    "CSRF_TRUSTED_ORIGINS": "http://127.0.0.1:4186,http://localhost:4186",
    "SECURE_SSL_REDIRECT": "false", "SECURE_HSTS_SECONDS": "0",
    "JWT_REFRESH_COOKIE_NAME": "glado_wbsb_refresh", "JWT_ACCOUNT_COOKIE_PREFIX": "glado_wbsb_account_",
    "JWT_REFRESH_COOKIE_SECURE": "false", "SESSION_COOKIE_SECURE": "false", "CSRF_COOKIE_SECURE": "false",
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
    "GLADO_WB_READ": "false", "GLADO_WB_WRITE": "false", "PAYMENTS_ENABLED": "false",
    "LOG_LEVEL": "WARNING",
})

from glado_project.settings import *  # noqa: E402,F403

if DATABASES["default"]["NAME"] != str(_home / "sandbox.sqlite3"):  # noqa: F405
    raise ImproperlyConfigured("Sandbox requires its own SQLite database.")
INSTALLED_APPS = [*INSTALLED_APPS, "wb_sandbox"]  # noqa: F405
WB_OFFICIAL_SANDBOX = True
ROOT_URLCONF = "wb_sandbox.urls"
MEDIA_ROOT = str(_home / "media")
SESSION_COOKIE_NAME = "glado_wbsb_session"
CSRF_COOKIE_NAME = "glado_wbsb_csrf"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_STORE_EAGER_RESULT = True
MIDDLEWARE = [*MIDDLEWARE, "wb_sandbox.api.PreviewOnly"]  # noqa: F405
