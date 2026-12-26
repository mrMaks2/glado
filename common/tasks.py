"""Operational heartbeat through the same scheduler, broker and API worker."""

import time

from celery import shared_task

from monitoring.broker import HEARTBEAT_KEY, client


@shared_task(ignore_result=True, expires=120, soft_time_limit=5, time_limit=10)
def monitoring_heartbeat():
    with client() as connection:
        connection.set(HEARTBEAT_KEY, int(time.time()), ex=600)
