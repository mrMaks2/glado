"""Regenerate the provisioned, version-controlled Grafana dashboards."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "monitoring/grafana/dashboards"
SOURCE = {"type": "prometheus", "uid": "glado-prometheus"}


def dashboard(uid, title, definitions):
    panels = []
    for index, (name, expression, unit, legend) in enumerate(definitions):
        panels.append(
            {
                "id": index + 1,
                "title": name,
                "type": "timeseries",
                "datasource": SOURCE,
                "gridPos": {
                    "h": 8,
                    "w": 12,
                    "x": (index % 2) * 12,
                    "y": (index // 2) * 8,
                },
                "targets": [
                    {
                        "refId": "A",
                        "expr": expression,
                        "legendFormat": legend,
                        "datasource": SOURCE,
                    }
                ],
                "fieldConfig": {
                    "defaults": {
                        "unit": unit,
                        "min": 0,
                        **({"max": 1} if unit == "percentunit" else {}),
                        "custom": {"drawStyle": "line", "fillOpacity": 10},
                    },
                    "overrides": [],
                },
                "options": {
                    "legend": {
                        "displayMode": "table",
                        "placement": "bottom",
                        "calcs": ["lastNotNull"],
                    },
                    "tooltip": {"mode": "multi"},
                },
            }
        )
    return {
        "uid": uid,
        "title": title,
        "tags": ["glado", "provisioned"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "refresh": "30s",
        "time": {"from": "now-6h", "to": "now"},
        "panels": panels,
        "links": [
            {
                "title": "Alertmanager (localhost / SSH tunnel)",
                "url": "http://localhost:9093",
                "targetBlank": True,
            }
        ],
        "annotations": {"list": []},
    }


DEFINITIONS = [
    (
        "glado-api",
        "GlaDO / API",
        [
            ("Scrape availability", 'up{job="glado-api"}', "short", "API"),
            (
                "Database / cache availability",
                'glado_dependency_up{job="glado-api"}',
                "short",
                "{{dependency}}",
            ),
            (
                "Requests per second by status",
                'sum by (status) (rate(glado_http_requests_total{job="glado-api"}[$__rate_interval]))',
                "reqps",
                "{{status}}",
            ),
            (
                "Server error ratio (5m)",
                "glado:http_errors:ratio5m",
                "percentunit",
                "5xx ratio",
            ),
            (
                "Latency p95 by route",
                'histogram_quantile(0.95, sum by (route, le) (rate(glado_http_request_duration_seconds_bucket{job="glado-api"}[$__rate_interval])))',
                "s",
                "{{route}}",
            ),
            (
                "Requests by route",
                'sum by (route) (rate(glado_http_requests_total{job="glado-api"}[$__rate_interval]))',
                "reqps",
                "{{route}}",
            ),
            (
                "Firing application alerts",
                'count by (alertname) (ALERTS{alertstate="firing",category="application"})',
                "short",
                "{{alertname}}",
            ),
            (
                "Scrape duration",
                'scrape_duration_seconds{job="glado-api"}',
                "s",
                "scrape",
            ),
        ],
    ),
    (
        "glado-workers",
        "GlaDO / Celery and WB",
        [
            (
                "Workers per required queue",
                'glado_celery_queue_workers{job="celery"}',
                "short",
                "{{queue}}",
            ),
            (
                "Waiting tasks including priorities",
                'glado_celery_queue_length{job="celery"}',
                "short",
                "{{queue}}",
            ),
            (
                "Observed task completions per second",
                'sum by (task_group,status) (rate(glado_celery_tasks_total{job="celery"}[$__rate_interval]))',
                "ops",
                "{{task_group}} / {{status}}",
            ),
            (
                "Successful task runtime p95",
                'histogram_quantile(0.95, sum by (task_group,le) (rate(glado_celery_task_runtime_seconds_bucket{job="celery"}[$__rate_interval])))',
                "s",
                "{{task_group}}",
            ),
            (
                "Scheduler heartbeat age",
                'time() - glado_beat_last_success_timestamp_seconds{job="celery"}',
                "s",
                "beat -> api",
            ),
            (
                "Exporter health",
                '{__name__=~"glado_broker_up|glado_celery_events_connected|glado_celery_inspection_up",job="celery"}',
                "short",
                "{{__name__}}",
            ),
            (
                "WB response attempts per second",
                'sum by (host,status) (rate(glado_wb_responses_total{job="celery"}[$__rate_interval]))',
                "reqps",
                "{{host}} / {{status}}",
            ),
            (
                "WB rate limits (15m)",
                'sum by (host) (increase(glado_wb_responses_total{job="celery",status="429"}[15m]))',
                "short",
                "{{host}}",
            ),
        ],
    ),
    (
        "glado-business",
        "GlaDO / Data quality",
        [
            (
                "Active cabinets",
                'glado_active_cabinets{job="glado-api"}',
                "short",
                "active",
            ),
            (
                "Stale cabinets (configured window >=48h)",
                'glado_stale_cabinets{job="glado-api"}',
                "short",
                "stale",
            ),
            (
                "Synchronization errors",
                'glado_sync_errors{job="glado-api"}',
                "short",
                "errors",
            ),
            (
                "WB token authorization errors",
                'glado_token_auth_errors{job="glado-api"}',
                "short",
                "tokens",
            ),
            (
                "Notification delivery errors",
                'glado_notification_delivery_errors{job="glado-api"}',
                "short",
                "errors",
            ),
            (
                "Automation kill switches (intentional stops included)",
                'glado_automation_kill_switches{job="glado-api"}',
                "short",
                "stopped",
            ),
        ],
    ),
    (
        "glado-infrastructure",
        "GlaDO / Infrastructure",
        [
            ("All scrape targets", "up", "short", "{{job}} / {{instance}}"),
            (
                "PostgreSQL connections",
                'sum by (instance) (pg_stat_database_numbackends{job="postgres"})',
                "short",
                "{{instance}}",
            ),
            (
                "Redis used memory",
                'redis_memory_used_bytes{job="redis"}',
                "bytes",
                "used",
            ),
            (
                "Redis evictions (15m)",
                'increase(redis_evicted_keys_total{job="redis"}[15m])',
                "short",
                "evictions",
            ),
            (
                "Backup / restore age (stage overlay)",
                '(time() - glado_backup_last_success_timestamp_seconds{job="celery"}) and (glado_backup_enabled{job="celery"} == 1)',
                "s",
                "{{kind}}",
            ),
            (
                "Host free disk fraction (Linux overlay)",
                'node_filesystem_avail_bytes{job="node",fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{job="node",fstype!~"tmpfs|overlay|squashfs"}',
                "percentunit",
                "{{mountpoint}}",
            ),
            (
                "Host CPU usage (Linux overlay)",
                '1 - avg by (instance) (rate(node_cpu_seconds_total{job="node",mode="idle"}[$__rate_interval]))',
                "percentunit",
                "{{instance}}",
            ),
            (
                "Host available memory (Linux overlay)",
                'node_memory_MemAvailable_bytes{job="node"}',
                "bytes",
                "available",
            ),
            (
                "Prometheus stored series",
                "prometheus_tsdb_head_series",
                "short",
                "series",
            ),
            (
                "Alertmanager notification failures",
                "increase(alertmanager_notifications_failed_total[15m])",
                "short",
                "{{integration}}",
            ),
        ],
    ),
]


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    for uid, title, panels in DEFINITIONS:
        (ROOT / f"{uid}.json").write_text(
            json.dumps(dashboard(uid, title, panels), indent=2) + "\n", encoding="utf-8"
        )
    print(f"Generated {len(DEFINITIONS)} dashboards in {ROOT}")
