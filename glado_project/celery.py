from celery import Celery
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'glado_project.settings')

app = Celery('glado_project')
app.config_from_object('django.conf:settings', namespace='CELERY')

# Явно указываем настройки брокера
app.conf.broker_url = os.getenv('REDIS_URL', 'redis://redis:6379/0')
app.conf.result_backend = os.getenv('REDIS_URL', 'redis://redis:6379/0')

app.conf.update(
    task_serializer='json',
    accept_content=['json'],
    result_serializer='json',
    timezone='Europe/Moscow',
    enable_utc=False,
)

app.autodiscover_tasks()



# from celery import Celery
# import os

# os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'glado_project.settings')
# app = Celery('glado_project')
# app.config_from_object('django.conf:settings', namespace='CELERY')
# app.autodiscover_tasks()
# app.conf.update(
#     timezone='UTC',
#     enable_utc=True,
#     worker_concurrency=32,
#     worker_max_tasks_per_child=100,
#     worker_max_memory_per_child=300000,
#     task_acks_late=True,
#     task_reject_on_worker_lost=True,
#     task_soft_time_limit=1700,
#     worker_prefetch_multiplier=1,
#     worker_autoscale=[24, 8],
#     task_always_eager=False,
#     task_store_errors_even_if_ignored=True,
#     result_expires=3600,
#     event_queue_expires=3600,
#     worker_send_task_events=True,
#     task_send_sent_event=True,
#     task_time_limit=3600,
#     broker_pool_limit=None,
# )