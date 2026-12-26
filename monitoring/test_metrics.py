import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import redis
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase, override_settings
from prometheus_client import CollectorRegistry, generate_latest

from monitoring.broker import queue_lengths
from monitoring.celery_exporter import WorkerMetrics


class WorkerMetricsTests(SimpleTestCase):
    def test_prepared_secrets_use_lf_and_survive_repeated_setup(self):
        from scripts import prepare_monitoring

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / "monitoring/prometheus/prometheus.yml"
            template.parent.mkdir(parents=True)
            template.write_text("environment: local\n")
            with patch.object(prepare_monitoring, "ROOT", root):
                prepare_monitoring.prepare()
                token = root / "monitoring/secrets/grafana-admin-password"
                original = token.read_bytes()
                self.assertNotIn(b"\r", original)
                self.assertTrue(original.endswith(b"\n"))
                prepare_monitoring.prepare()
                self.assertEqual(token.read_bytes(), original)

    @patch.dict(os.environ, {"MONITORING_WB_METRICS_ENABLED": "true"})
    @patch("monitoring.broker._retry_after", 0)
    @patch("monitoring.broker.client", side_effect=redis.ConnectionError())
    def test_wb_monitoring_fails_open_with_a_circuit_breaker(self, connection):
        from monitoring.broker import observe_wb_response

        for _ in range(2):
            observe_wb_response(
                "https://content-api.wildberries.ru/content/v2/get/cards/list", 429
            )
        self.assertEqual(connection.call_count, 1)

    def test_priority_queue_lengths_include_all_kombu_lists(self):
        connection = MagicMock()
        pipeline = connection.pipeline.return_value.__enter__.return_value
        pipeline.execute.return_value = [1, 2, 3, 4] * 5
        self.assertEqual(
            queue_lengths(connection),
            dict.fromkeys(("api", "stats", "automation", "browser", "long"), 10),
        )
        self.assertEqual(pipeline.llen.call_count, 20)
        pipeline.llen.assert_any_call("api\x06\x163")

    def test_events_are_bounded_and_do_not_export_task_ids_or_arguments(self):
        registry = CollectorRegistry()
        metrics = WorkerMetrics(registry)
        for index in range(8300):
            metrics.event(
                {
                    "type": "task-received",
                    "uuid": str(index),
                    "name": "invented.custom",
                    "args": "private",
                }
            )
        self.assertEqual(len(metrics.tasks), 8192)
        metrics.event({"type": "task-succeeded", "uuid": "8299", "runtime": 2.5})
        metrics.event(
            {
                "type": "task-failed",
                "uuid": "unseen-private-id",
                "exception": "private error",
            }
        )
        output = generate_latest(registry).decode()
        self.assertIn('status="succeeded",task_group="other"', output)
        self.assertNotIn("unseen-private-id", output)
        self.assertNotIn("private", output)
        self.assertNotIn("invented.custom", output)

    def test_failed_poll_exports_unavailability_without_fake_empty_queues(self):
        registry = CollectorRegistry()
        metrics = WorkerMetrics(registry)
        connection, app = MagicMock(), MagicMock()
        app.conf.broker_transport_options = {}
        connection.pipeline.side_effect = redis.ConnectionError()
        app.control.inspect.return_value.active_queues.side_effect = OSError()
        metrics.poll(connection, app)
        output = generate_latest(registry).decode()
        self.assertIn("glado_broker_up 0.0", output)
        self.assertIn("glado_celery_inspection_up 0.0", output)
        self.assertIn('glado_celery_queue_length{queue="api"} NaN', output)

    def test_poll_counts_workers_per_queue_and_exports_shared_wb_counters(self):
        registry = CollectorRegistry()
        metrics = WorkerMetrics(registry)
        connection, app = MagicMock(), MagicMock()
        app.conf.broker_transport_options = {}
        connection.pipeline.return_value.__enter__.return_value.execute.return_value = [
            0
        ] * 20
        connection.get.return_value = "123456"
        connection.hgetall.return_value = {
            "content-api.wildberries.ru|429": "4",
            "private-host|200": "99",
        }
        app.control.inspect.return_value.active_queues.return_value = {
            "worker-1": [{"name": "api"}, {"name": "stats"}],
            "worker-2": [{"name": "api"}],
        }
        metrics.poll(connection, app)
        output = generate_latest(registry).decode()
        self.assertIn('glado_celery_queue_workers{queue="api"} 2.0', output)
        self.assertIn('glado_celery_queue_workers{queue="browser"} 0.0', output)
        self.assertIn(
            'glado_wb_responses_total{host="content-api.wildberries.ru",status="429"} 4.0',
            output,
        )
        self.assertNotIn("private-host", output)

    def test_gunicorn_counters_aggregate_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": directory}
            program = "from prometheus_client import Counter; c=Counter('test_counter_total','test'); c.inc()"
            for _ in range(2):
                subprocess.run(
                    [sys.executable, "-c", program],
                    env=environment,
                    check=True,
                    capture_output=True,
                )
            program = "from prometheus_client import CollectorRegistry, multiprocess, generate_latest; r=CollectorRegistry(); multiprocess.MultiProcessCollector(r); print(generate_latest(r).decode())"
            result = subprocess.run(
                [sys.executable, "-c", program],
                env=environment,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("test_counter_total 2.0", result.stdout)


@override_settings(METRICS_TOKEN="monitoring-test-secret")
class MetricsEndpointTests(TestCase):
    def test_authentication_handles_invalid_unicode_and_never_redirects_to_login(self):
        for header in (
            "",
            "monitoring-test-secret",
            "Basic monitoring-test-secret",
            "Bearer wrong",
            "Bearer \u041f\u0440\u0438\u0432\u0435\u0442",
        ):
            self.assertEqual(
                self.client.get("/metrics/", HTTP_AUTHORIZATION=header).status_code, 404
            )

    @override_settings(SECURE_SSL_REDIRECT=True)
    @patch("glado_project.views._queue_lengths", return_value={"api": 0})
    def test_scrape_works_on_private_http_and_is_not_cacheable(self, queues):
        response = self.client.get(
            "/metrics/", HTTP_AUTHORIZATION="Bearer monitoring-test-secret"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertIn(
            'glado_dependency_up{dependency="database"} 1', response.content.decode()
        )

    @patch("glado_project.views._business_metrics", side_effect=DatabaseError())
    def test_http_metrics_remain_available_when_database_fails(self, business):
        response = self.client.get(
            "/metrics/", HTTP_AUTHORIZATION="Bearer monitoring-test-secret"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'glado_dependency_up{dependency="database"} 0', response.content.decode()
        )

    def test_unmatched_urls_never_create_unbounded_route_labels(self):
        self.client.get("/unknown-private-sku-123456/")
        with patch("glado_project.views._queue_lengths", return_value={}):
            response = self.client.get(
                "/metrics/", HTTP_AUTHORIZATION="Bearer monitoring-test-secret"
            )
        output = response.content.decode()
        self.assertIn('route="unmatched"', output)
        self.assertNotIn("unknown-private-sku-123456", output)
