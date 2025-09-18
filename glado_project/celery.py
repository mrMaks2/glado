from celery import Celery
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'glado_project.settings')
app = Celery('glado_project')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
app.conf.update(
    timezone='UTC',
    enable_utc=True,
)