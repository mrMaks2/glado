"""Disposable process-level crash proof. Never shipped in production images."""
import os
import time
from celery import shared_task
from django.conf import settings
from monitoring.broker import client

@shared_task(acks_late=True,reject_on_worker_lost=True,soft_time_limit=25,time_limit=30)
def release_crash_probe(key):
    if settings.SETTINGS_MODULE != 'wb_simulator.settings' or not key.startswith('release-crash:'):
        raise ValueError('Isolated release probe only')
    with client() as connection:
        attempt=connection.incr(key+':attempt'); connection.expire(key+':attempt',120)
        if attempt==1:
            connection.set(key+':pid',os.getpid(),ex=120)
            time.sleep(20)
        return {'attempt':attempt,'pid':os.getpid()}


@shared_task(soft_time_limit=5, time_limit=10)
def parallel_probe():
    if settings.SETTINGS_MODULE != 'wb_simulator.settings':
        raise ValueError('Isolated release probe only')
    time.sleep(0.35)
    return {'pid': os.getpid()}
