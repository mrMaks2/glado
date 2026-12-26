"""A separate, bounded Celery events exporter; no task IDs or arguments exposed.

Run with python -m monitoring.celery_exporter. Events are operational estimates,
not an audit log. Counters reset on restart; heartbeat/queue gauges are polled.
"""

import logging
import math
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path

import redis
from celery import Celery
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    start_http_server,
)
from prometheus_client.core import CounterMetricFamily

from monitoring.broker import (
    HEARTBEAT_KEY,
    QUEUES,
    WB_HOSTS,
    WB_KEY,
    client,
    queue_lengths,
)

logger = logging.getLogger(__name__)
TASK_GROUPS = frozenset(
    (
        "api_tokens",
        "payments",
        "statistics_app",
        "leftovers",
        "price_tools",
        "promotion_tools",
        "feedback_tools",
        "ab_tests",
        "search_tools",
        "support_chat",
        "workspaces",
        "common",
    )
)


class WorkerMetrics:
    def __init__(self, registry):
        self.lock = threading.Lock()
        self.tasks = OrderedDict()
        self.wb_counts = {}
        self.tasks_total = Counter(
            "glado_celery_tasks_total",
            "Terminal/retry task events observed (not guaranteed delivery).",
            ("task_group", "status"),
            registry=registry,
        )
        self.runtime = Histogram(
            "glado_celery_task_runtime_seconds",
            "Runtime of successful tasks observed in worker events.",
            ("task_group",),
            buckets=(0.1, 1, 5, 15, 30, 60, 120, 300, 600, 1200, 3600),
            registry=registry,
        )
        self.connected = Gauge(
            "glado_celery_events_connected",
            "Exporter connected to the Celery event stream.",
            registry=registry,
        )
        self.broker_up = Gauge(
            "glado_broker_up", "Broker metrics poll succeeded.", registry=registry
        )
        self.inspection_up = Gauge(
            "glado_celery_inspection_up",
            "Worker active-queues RPC completed without transport error.",
            registry=registry,
        )
        self.queue = Gauge(
            "glado_celery_queue_length",
            "Waiting tasks including all four Redis priority lists.",
            ("queue",),
            registry=registry,
        )
        self.workers = Gauge(
            "glado_celery_queue_workers",
            "Workers responding to active-queues RPC per required queue.",
            ("queue",),
            registry=registry,
        )
        self.beat = Gauge(
            "glado_beat_last_success_timestamp_seconds",
            "Last heartbeat executed through beat, broker and API worker; zero means missing.",
            registry=registry,
        )
        self.polled = Gauge(
            "glado_monitoring_last_poll_timestamp_seconds",
            "Last completed exporter poll.",
            registry=registry,
        )
        self.backup_success = Gauge(
            "glado_backup_last_success_timestamp_seconds",
            "Last successful backup or restore verification; zero means missing.",
            ("kind",),
            registry=registry,
        )
        self.backup_enabled = Gauge(
            "glado_backup_enabled",
            "Whether backup check is enabled on this installation.",
            ("kind",),
            registry=registry,
        )
        for queue in QUEUES:
            self.queue.labels(queue).set(0)
            self.workers.labels(queue).set(0)
        registry.register(self)

    def collect(self):
        metric = CounterMetricFamily(
            "glado_wb_responses_total",
            "Shared WB HTTP response attempts, including retries; Redis restart resets counters.",
            labels=("host", "status"),
        )
        with self.lock:
            counts = dict(self.wb_counts)
        for (host, status), value in counts.items():
            metric.add_metric((host, status), value)
        yield metric

    def event(self, event):
        event_type = event.get("type", "")
        task_id = event.get("uuid")
        if not task_id or event_type not in {
            "task-sent",
            "task-received",
            "task-succeeded",
            "task-failed",
            "task-retried",
            "task-revoked",
        }:
            return
        name = str(event.get("name", "")).split(".", 1)[0]
        group = name if name in TASK_GROUPS else "other"
        with self.lock:
            if event_type in {"task-sent", "task-received"}:
                self.tasks[task_id] = (group, time.monotonic())
                self.tasks.move_to_end(task_id)
                # Bound both memory and time even if a worker dies mid-task.
                cutoff = time.monotonic() - 7200
                while self.tasks and (
                    len(self.tasks) > 8192
                    or next(iter(self.tasks.values()))[1] < cutoff
                ):
                    self.tasks.popitem(last=False)
                return
            group = self.tasks.pop(task_id, (group, 0))[0]
        self.tasks_total.labels(group, event_type.removeprefix("task-")).inc()
        if event_type == "task-succeeded":
            try:
                runtime = float(event.get("runtime"))
            except (TypeError, ValueError):
                return
            if math.isfinite(runtime) and runtime >= 0:
                self.runtime.labels(group).observe(runtime)

    def poll(self, connection, app):
        try:
            lengths = queue_lengths(connection, app.conf.broker_transport_options)
            heartbeat = float(connection.get(HEARTBEAT_KEY) or 0)
            raw_counts = connection.hgetall(WB_KEY)
            counts = {}
            for key, raw_value in raw_counts.items():
                host, _, status = key.partition("|")
                if host in WB_HOSTS and status in {
                    "1xx",
                    "2xx",
                    "3xx",
                    "4xx",
                    "5xx",
                    "401",
                    "403",
                    "429",
                    "other",
                }:
                    counts[host, status] = max(0, int(raw_value))
            with self.lock:
                self.wb_counts = counts
            for queue, length in lengths.items():
                self.queue.labels(queue).set(length)
            self.beat.set(heartbeat)
            self.broker_up.set(1)
        except (redis.RedisError, OSError, ValueError):
            self.broker_up.set(0)
            for queue in QUEUES:
                self.queue.labels(queue).set(float("nan"))
        try:
            active_queues = app.control.inspect(timeout=3).active_queues() or {}
            counts = dict.fromkeys(QUEUES, 0)
            for queues in active_queues.values():
                for queue in {item.get("name") for item in queues} & set(QUEUES):
                    counts[queue] += 1
            for queue, count in counts.items():
                self.workers.labels(queue).set(count)
            self.inspection_up.set(1)
        except Exception:
            # A broken monitoring transport must not stop subsequent polls.
            self.inspection_up.set(0)
        for kind, directory in (
            ("postgres", "/backups"),
            ("restore", "/restore-check"),
            ("offsite", "/offsite-state"),
        ):
            path = Path(directory)
            enabled = path.is_dir() and not (path / ".disabled").exists()
            self.backup_enabled.labels(kind).set(int(enabled))
            try:
                timestamp = (
                    int((path / ".last_success").read_text().strip()) if enabled else 0
                )
            except (OSError, ValueError):
                timestamp = 0
            self.backup_success.labels(kind).set(timestamp)
        self.polled.set(time.time())


def consume(app, metrics, stop):
    while not stop.is_set():
        try:
            with app.connection() as connection:
                connection.ensure_connection(max_retries=1)
                metrics.connected.set(1)
                receiver = app.events.Receiver(
                    connection, handlers={"*": metrics.event}
                )
                receiver.capture(limit=None, timeout=None, wakeup=True)
        except Exception:
            metrics.connected.set(0)
            logger.warning(
                "Celery events connection lost; reconnecting without logging credentials"
            )
            stop.wait(5)


def main():
    logging.basicConfig(level=logging.INFO)
    broker = os.getenv("CELERY_BROKER_URL") or os.getenv(
        "REDIS_URL", "redis://redis:6379/0"
    )
    app = Celery("glado_monitoring", broker=broker)
    app.conf.update(
        broker_connection_timeout=3,
        broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 3},
    )
    registry = CollectorRegistry()
    metrics = WorkerMetrics(registry)
    stop = threading.Event()
    server, thread = start_http_server(
        int(os.getenv("MONITORING_EXPORTER_PORT", "9808")),
        addr=os.getenv("MONITORING_EXPORTER_BIND", "0.0.0.0"),
        registry=registry,
    )
    threading.Thread(target=consume, args=(app, metrics, stop), daemon=True).start()
    try:
        with client(broker) as connection:
            while not stop.is_set():
                metrics.poll(connection, app)
                stop.wait(30)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.shutdown()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
