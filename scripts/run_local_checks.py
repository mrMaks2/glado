"""Run Django checks against an isolated SQLite test DB without service credentials.

Usage: python scripts/run_local_checks.py test [app ...] --noinput
       python scripts/run_local_checks.py makemigrations --check --dry-run
"""

import os
import sys
import tempfile
from pathlib import Path
from django.core.management import execute_from_command_line


root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
empty_environment = tempfile.TemporaryDirectory(prefix="glado-audit-")
environment_path = Path(empty_environment.name) / "empty.env"
environment_path.write_text("", encoding="utf-8")
os.environ.update(
    {
        "DJANGO_SETTINGS_MODULE": "glado_project.settings",
        "DJANGO_ENV_FILE": str(environment_path),
        "USE_SQLITE_DATABASE": "True",
        "SQLITE_DATABASE_NAME": ":memory:",
        "USE_LOCMEM_CACHE": "True",
        "S3_ENABLED": "False",
        "SENTRY_DSN": "",
        "WB_SERVICE_SECRET": "",
        "SECRET_KEY": "local-audit-testing-only-32-byte-secret",
        "FIELD_ENCRYPTION_KEYS": "",
        "FIELD_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        "SECURE_SSL_REDIRECT": "False",
        "LOG_LEVEL": "CRITICAL",
        "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    }
)
if __name__ == "__main__":
    execute_from_command_line(["manage.py", *sys.argv[1:]])
