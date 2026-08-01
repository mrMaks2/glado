from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from accounts.models import TrafficSource
from accounts.utils.traffic_presence import (
    ONLINE_KEY_TTL_SECONDS,
    ONLINE_VISITORS_KEY,
    get_online_visitor_count,
    touch_online_visitor,
)


class TrafficPresenceTests(TestCase):
    def test_touch_uses_atomic_redis_pipeline_and_returns_unique_count(self):
        now = timezone.now()
        visitor_id = str(uuid4())
        connection = MagicMock()
        pipeline = connection.pipeline.return_value.__enter__.return_value
        pipeline.execute.return_value = [1, 0, True, 7]

        with patch("accounts.utils.traffic_presence._redis_connection", return_value=connection):
            count = touch_online_visitor(visitor_id, now=now)

        self.assertEqual(count, 7)
        pipeline.zadd.assert_called_once_with(ONLINE_VISITORS_KEY, {visitor_id: now.timestamp()})
        pipeline.expire.assert_called_once_with(ONLINE_VISITORS_KEY, ONLINE_KEY_TTL_SECONDS)
        pipeline.zcard.assert_called_once_with(ONLINE_VISITORS_KEY)

    def test_database_fallback_counts_only_recent_human_visitors(self):
        now = timezone.now()
        recent = self._traffic_source(is_human=True)
        stale = self._traffic_source(is_human=True)
        self._traffic_source(is_human=False)
        TrafficSource.objects.filter(pk=recent.pk).update(last_activity=now - timedelta(seconds=10))
        TrafficSource.objects.filter(pk=stale.pk).update(last_activity=now - timedelta(minutes=5))

        with patch(
            "accounts.utils.traffic_presence._redis_connection",
            side_effect=NotImplementedError,
        ):
            count = get_online_visitor_count(now=now)

        self.assertEqual(count, 1)

    @staticmethod
    def _traffic_source(*, is_human):
        return TrafficSource.objects.create(
            visitor_id=str(uuid4()),
            session_key=uuid4().hex[:40],
            landing_page="https://glado.systems/",
            is_human=is_human,
        )
