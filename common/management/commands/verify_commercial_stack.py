import socket
import uuid
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = 'Verify isolated PostgreSQL, Redis and an actual Celery worker; never use production settings.'

    def handle(self, *args, **options):
        if settings.SETTINGS_MODULE != 'wb_simulator.settings' or connection.vendor != 'postgresql':
            raise CommandError('Requires the isolated WB simulator PostgreSQL stack')
        if settings.DATABASES['default']['NAME'] != 'glado_sim':
            raise CommandError('Refuses a non-simulator database')
        key='acceptance-probe:'+uuid.uuid4().hex
        cache.set(key, 'ready', 30)
        if cache.get(key) != 'ready':
            raise CommandError('Redis cache failed')
        cache.delete(key)
        from glado_project.celery import app
        if app.conf.task_always_eager:
            raise CommandError('Eager Celery is not process-level evidence')
        result=app.send_task('accounts.tasks.resource_worker_probe', queue='api').get(timeout=45)
        if result['host'] == socket.gethostname():
            raise CommandError('Worker must be a separate container')
        self.stdout.write(self.style.SUCCESS('PostgreSQL / Redis / separate Celery worker verified'))
