from celery import Celery
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'glado_project.settings')

app = Celery('glado_project')
app.config_from_object('django.conf:settings', namespace='CELERY')

# Явно указываем настройки брокера с параметрами устойчивости
redis_url = os.getenv('REDIS_URL', 'redis://redis:6379/0')
app.conf.broker_url = os.getenv('CELERY_BROKER_URL', redis_url)
app.conf.result_backend = os.getenv('CELERY_RESULT_BACKEND', redis_url)

# Критически важные настройки для устойчивости
app.conf.broker_connection_retry_on_startup = True
app.conf.broker_connection_retry = True
app.conf.broker_connection_max_retries = 100
app.conf.broker_transport_options = {
    'visibility_timeout': 7200,  # 2 hours
    'socket_keepalive': True,
    'socket_timeout': 60,
    'retry_on_timeout': True,
    'max_connections': 10,
}

app.conf.update(
    task_serializer='json',
    accept_content=['json'],
    result_serializer='json',
    timezone='Europe/Moscow',
    enable_utc=False,
    # Настройки worker для лучшей устойчивости
    worker_concurrency=int(os.getenv('CELERY_WORKER_CONCURRENCY', '2')),
    worker_max_tasks_per_child=50,
    worker_max_memory_per_child=200000,  # ~200MB
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_soft_time_limit=1700,
    worker_prefetch_multiplier=1,
    task_always_eager=os.getenv('CELERY_TASK_ALWAYS_EAGER', 'False').lower() == 'true',
    task_store_eager_result=os.getenv('CELERY_TASK_STORE_EAGER_RESULT', 'False').lower() == 'true',
    task_store_errors_even_if_ignored=True,
    result_expires=3600,
    event_queue_expires=3600,
    worker_send_task_events=True,
    task_send_sent_event=True,
    task_time_limit=1800,  # 30 minutes
    broker_pool_limit=10,
    broker_heartbeat=0,
    task_default_queue='api',
    task_routes={
        'api_tokens.tasks.*': {'queue': 'api'},
        'payments.tasks.*': {'queue': 'api'},
        'statistics_app.tasks.*': {'queue': 'stats'},
        'leftovers.tasks.*': {'queue': 'long'},
        'price_tools.tasks.*': {'queue': 'automation'},
        'promotion_tools.tasks.*': {'queue': 'automation'},
        'feedback_tools.tasks.*': {'queue': 'automation'},
        'ab_tests.tasks.*': {'queue': 'automation'},
        'search_tools.tasks.*': {'queue': 'automation'},
        'support_chat.tasks.*': {'queue': 'api'},
    },
    task_annotations={
        'statistics_app.tasks.*': {'soft_time_limit': 1700, 'time_limit': 1800},
        'leftovers.tasks.*': {'soft_time_limit': 3500, 'time_limit': 3600},
        # A 100-cabinet DOM batch is intentionally rate-limited to 10 navigations/minute.
        'price_tools.tasks.*': {'soft_time_limit': 1100, 'time_limit': 1200},
        'promotion_tools.tasks.*': {'soft_time_limit': 240, 'time_limit': 300},
        'feedback_tools.tasks.*': {'soft_time_limit': 240, 'time_limit': 300},
        'ab_tests.tasks.*': {'soft_time_limit': 850, 'time_limit': 900},
        'search_tools.tasks.*': {'soft_time_limit': 850, 'time_limit': 900},
    },
)

app.autodiscover_tasks()
