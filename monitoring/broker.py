"""Broker access is bounded, read-only on scrapes, and independent of cache DB."""

import os
import time
from urllib.parse import urlsplit

import redis

QUEUES = ("api", "stats", "automation", "browser", "long")
HEARTBEAT_KEY = "glado:monitoring:beat_last_success"
WB_KEY = "glado:monitoring:wb_responses"
WB_HOSTS = frozenset(
    (
        "common-api.wildberries.ru",
        "content-api.wildberries.ru",
        "discounts-prices-api.wildberries.ru",
        "advert-api.wildberries.ru",
        "statistics-api.wildberries.ru",
        "seller-analytics-api.wildberries.ru",
        "feedbacks-api.wildberries.ru",
        "marketplace-api.wildberries.ru",
    )
)
_retry_after = 0


def client(url=None):
    endpoint = url or os.getenv("CELERY_BROKER_URL")
    if not endpoint:
        from django.conf import settings

        endpoint = settings.REDIS_URL
    return redis.Redis.from_url(
        endpoint, socket_connect_timeout=0.5, socket_timeout=0.5, decode_responses=True
    )


def queue_lengths(connection, transport_options=None):
    # Kombu Redis priority queues have four lists by default, not just LLEN(queue).
    transport = transport_options or {}
    steps = transport.get("priority_steps", (0, 3, 6, 9))
    separator = transport.get("sep", "\x06\x16")
    prefix = transport.get("global_keyprefix", "")
    with connection.pipeline(transaction=False) as pipeline:
        for queue in QUEUES:
            for step in steps:
                pipeline.llen(prefix + queue + (separator + str(step) if step else ""))
        values = pipeline.execute()
    return {
        queue: sum(values[index * len(steps) : (index + 1) * len(steps)])
        for index, queue in enumerate(QUEUES)
    }


def observe_wb_response(url, status):
    """Optional cross-process counters. No tokens/URLs/identifiers enter Redis.

    Do not delay WB work during monitoring failure: short timeouts and a local
    30-second circuit breaker. Redis restart resets counters; Prometheus rate
    handles this. This counter measures attempts, including retries, not sales.
    """
    global _retry_after
    if (
        os.getenv("MONITORING_WB_METRICS_ENABLED", "false").lower() != "true"
        or time.monotonic() < _retry_after
    ):
        return
    host = urlsplit(url).hostname
    if host not in WB_HOSTS:
        return
    code = str(status) if status in {401, 403, 429} else f"{int(status) // 100}xx"
    if code not in {"1xx", "2xx", "3xx", "4xx", "5xx", "401", "403", "429"}:
        code = "other"
    try:
        with client() as connection:
            connection.hincrby(WB_KEY, f"{host}|{code}", 1)
    except (redis.RedisError, OSError, ValueError):
        _retry_after = time.monotonic() + 30
