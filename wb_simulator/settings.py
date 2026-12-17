"""Isolated settings for local or production-like WB sandbox deployments."""

import os
from pathlib import Path

os.environ["DJANGO_ENV_FILE"] = str(Path(__file__).with_name("empty.env"))
defaults = {
    "USE_SQLITE_DATABASE": "True", "SQLITE_DATABASE_NAME": ".wb-sim/glado.sqlite3",
    "USE_LOCMEM_CACHE": "True", "S3_ENABLED": "False", "SENTRY_DSN": "",
    "SECRET_KEY": "glado-wb-simulator-isolated-testing-secret",
    "FIELD_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
    "FIELD_ENCRYPTION_KEYS": "", "SECURE_SSL_REDIRECT": "False", "DEBUG": "True",
    "JWT_REFRESH_COOKIE_SECURE": "False", "SESSION_COOKIE_SECURE": "False",
    "CSRF_COOKIE_SECURE": "False", "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
    "CELERY_TASK_ALWAYS_EAGER": "True", "CELERY_TASK_STORE_EAGER_RESULT": "True",
    "WB_SIMULATOR_URL": "http://127.0.0.1:8099",
    "CHROME_PATH": "C:/Program Files/Google/Chrome/Application/chrome.exe" if os.name == "nt" else "/usr/bin/chromium",
    "CHROME_HEADLESS": "True", "WB_DOM_PAGE_TIMEOUT": "6", "WB_REPRICER_DOM_ATTEMPTS": "1",
    "ALLOWED_HOSTS": "localhost,127.0.0.1,web,testserver", "LOG_LEVEL": "ERROR",
}
for name, value in defaults.items():
    os.environ.setdefault(name, value)
os.environ["S3_ENABLED"] = "False"
os.environ["SENTRY_DSN"] = ""
if os.getenv("WB_SIMULATOR_SMTP_CAPTURE") == "1":
    if os.getenv("EMAIL_HOST") != "smtp-capture" or os.getenv("EMAIL_PORT") != "1025":
        raise RuntimeError("Simulator SMTP is restricted to the isolated capture server")
    os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.smtp.EmailBackend"
else:
    os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.locmem.EmailBackend"
if os.environ["USE_SQLITE_DATABASE"].lower() not in {"true", "1", "yes", "on"}:
    if (os.getenv("WB_SIMULATOR_ALLOW_POSTGRES") != "1"
            or os.getenv("DB_NAME") != "glado_sim" or os.getenv("DB_USER") != "glado_sim"):
        raise RuntimeError("WB simulator PostgreSQL requires explicit opt-in and the dedicated glado_sim database/user")

from glado_project.settings import *  # noqa: E402,F403

INSTALLED_APPS = [*INSTALLED_APPS, "wb_simulator.apps.WBSimulatorConfig"]  # noqa: F405
MEDIA_ROOT = str(Path(os.environ["SQLITE_DATABASE_NAME"]).parent / "media")
if DATABASES["default"]["ENGINE"].endswith("sqlite3"):  # noqa: F405
    # These disposable databases favour short test runs over power-loss durability.
    DATABASES["default"]["OPTIONS"] = {"init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;", "transaction_mode": "IMMEDIATE", "timeout": 30}  # noqa: F405

# These limits only meter the loopback fixtures, never a provider.
WB_ISOLATED_PUBLIC_FIXTURES = True
PARSER_BILLING_CAP_VERIFIED = True
EXTERNAL_MONTHLY_BUDGET_KOPECKS = 500000
