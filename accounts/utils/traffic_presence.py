import logging
from datetime import timedelta

from django.utils import timezone
from django_redis import get_redis_connection
from redis.exceptions import RedisError

from accounts.models import TrafficSource


logger = logging.getLogger(__name__)

ONLINE_VISITORS_KEY = "glado:traffic:online-visitors:v1"
ONLINE_WINDOW_SECONDS = 60
ONLINE_KEY_TTL_SECONDS = ONLINE_WINDOW_SECONDS * 3


def _redis_connection():
    return get_redis_connection("default")


def _cutoff_timestamp(now):
    return (now - timedelta(seconds=ONLINE_WINDOW_SECONDS)).timestamp()


def _database_online_count(now):
    cutoff = now - timedelta(seconds=ONLINE_WINDOW_SECONDS)
    return TrafficSource.objects.filter(is_human=True, last_activity__gte=cutoff).count()


def touch_online_visitor(visitor_id, *, now=None):
    """Mark one verified browser as online and return the current unique count."""
    now = now or timezone.now()
    try:
        connection = _redis_connection()
        with connection.pipeline() as pipeline:
            pipeline.zadd(ONLINE_VISITORS_KEY, {visitor_id: now.timestamp()})
            pipeline.zremrangebyscore(ONLINE_VISITORS_KEY, "-inf", _cutoff_timestamp(now))
            pipeline.expire(ONLINE_VISITORS_KEY, ONLINE_KEY_TTL_SECONDS)
            pipeline.zcard(ONLINE_VISITORS_KEY)
            results = pipeline.execute()
        return int(results[-1])
    except (RedisError, NotImplementedError, AttributeError, TypeError, ValueError):
        # Redis is the production path. The indexed database fallback keeps the
        # counter useful during a cache outage and in local test environments.
        logger.debug("Traffic presence Redis is unavailable; using database fallback", exc_info=True)
        TrafficSource.objects.filter(visitor_id=visitor_id, is_human=True).update(last_activity=now)
        return _database_online_count(now)


def get_online_visitor_count(*, now=None):
    """Count verified browsers active during the current presence window."""
    now = now or timezone.now()
    try:
        connection = _redis_connection()
        with connection.pipeline() as pipeline:
            pipeline.zremrangebyscore(ONLINE_VISITORS_KEY, "-inf", _cutoff_timestamp(now))
            pipeline.zcard(ONLINE_VISITORS_KEY)
            results = pipeline.execute()
        return int(results[-1])
    except (RedisError, NotImplementedError, AttributeError, TypeError, ValueError):
        logger.debug("Traffic presence Redis is unavailable; using database fallback", exc_info=True)
        return _database_online_count(now)
