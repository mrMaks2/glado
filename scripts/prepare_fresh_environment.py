"""Prepare private files for a NEW database only. Never edit an existing env."""
import argparse
import os
import secrets
from pathlib import Path
from cryptography.fernet import Fernet

parser = argparse.ArgumentParser()
parser.add_argument('--directory', required=True)
args = parser.parse_args()
directory = Path(args.directory).resolve()
directory.mkdir(mode=0o700, parents=True, exist_ok=True)
app = directory / 'app.env'
database = directory / 'database.env'
if app.exists() or database.exists():
    parser.error('Refusing to overwrite an existing environment')
password = secrets.token_urlsafe(36)
values = {
    'DJANGO_ENV_FILE': '/run/no-legacy-env', 'DJANGO_SETTINGS_MODULE': 'glado_project.settings',
    'SECRET_KEY': secrets.token_urlsafe(64), 'FIELD_ENCRYPTION_KEY': Fernet.generate_key().decode(),
    'METRICS_TOKEN': secrets.token_urlsafe(36), 'DEBUG': 'False', 'USE_SQLITE_DATABASE': 'False',
    'DB_NAME': 'glado', 'DB_USER': 'glado_app', 'DB_PASSWORD': password, 'DB_HOST': 'db',
    'USE_LOCMEM_CACHE': 'False', 'REDIS_URL': 'redis://redis:6379/0', 'CACHE_REDIS_URL': 'redis://redis:6379/1',
    'CELERY_BROKER_URL': 'redis://redis:6379/0', 'CELERY_RESULT_BACKEND': 'redis://redis:6379/0',
    'CELERY_TASK_ALWAYS_EAGER': 'False', 'SECURE_SSL_REDIRECT': 'True', 'SESSION_COOKIE_SECURE': 'True',
    'CSRF_COOKIE_SECURE': 'True', 'JWT_REFRESH_COOKIE_SECURE': 'True', 'SECURE_HSTS_SECONDS': '31536000',
    'ALLOWED_HOSTS': 'www.glado.systems,glado.systems,localhost,127.0.0.1',
    'FRONTEND_URL': 'https://www.glado.systems', 'CSRF_TRUSTED_ORIGINS': 'https://www.glado.systems',
    'GLADO_PRODUCTION': '1', 'GLADO_WB_READ': 'False', 'GLADO_WB_WRITE': 'False',
    'PAYMENTS_ENABLED': 'False', 'PARSER_BILLING_CAP_VERIFIED': 'False', 'S3_ENABLED': 'False',
    'EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend', 'EMAIL_HOST': '',
    'LEGAL_OPERATOR_VERIFIED': 'False', 'PD_OPERATOR_NOTICE_VERIFIED': 'False',
    'DATA_LOCALIZATION_VERIFIED': 'False', 'DATA_RETENTION_VERIFIED': 'False',
    'PUBLIC_DATA_ACCESS_VERIFIED': 'False', 'ERROR_REPORTING_VERIFIED': 'False',
    'MONITORING_WB_METRICS_ENABLED': 'true',
}
db = {'POSTGRES_DB':'glado','POSTGRES_USER':'glado_admin','POSTGRES_PASSWORD':secrets.token_urlsafe(36),
      'APP_DB_USER':'glado_app','APP_DB_PASSWORD':password}
for path, entries in ((app, values), (database, db)):
    with path.open('x',encoding='utf-8',newline='\n') as stream:
        stream.write(''.join(f'{key}={value}\n' for key,value in entries.items()))
    os.chmod(path,0o600)
print('Created two private environment files; no secret values logged. Commercial dependencies remain disabled.')
