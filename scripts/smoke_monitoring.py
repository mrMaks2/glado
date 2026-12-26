"""Exercise the complete Docker monitoring chain with disposable test data.

No production env, WB credentials, external receivers or application volumes.
Only the unique Docker Compose project created here is removed on exit.
"""

import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml
from prometheus_client.parser import text_string_to_metric_families

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "monitoring/generated/smoke"


def wait_for(check, description, timeout=180):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                print("PASS", description, flush=True)
                return value
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            AssertionError,
        ) as error:
            last_error = type(error).__name__
        time.sleep(2)
    raise RuntimeError(f"Timed out: {description}; last error type: {last_error}")


def main(pause_for_capture=None, resume_project=None):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    project = "glado-monitoring-smoke-" + datetime.now(timezone.utc).strftime(
        "%Y%m%d%H%M%S"
    )
    if resume_project:
        if not re.fullmatch(r"glado-monitoring-smoke-\d{14}", resume_project):
            raise ValueError("Only the generated isolated monitoring smoke project can be resumed")
        project = resume_project
    environment = {**os.environ, "MONITORING_SMOKE_NETWORK": project + "-application"}
    # Remove ambient Compose/env settings that could select another deployment.
    for key in (
        "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
    ):
        environment.pop(key, None)
    prefix = [
        "docker",
        "compose",
        "--env-file",
        str(ROOT / "wb_simulator/empty.env"),
        "-f",
        "docker-compose.monitoring.yml",
        "-f",
        "monitoring/compose.smoke.yml",
        "-p",
        project,
    ]

    def compose(*arguments, capture=True, check=True):
        return subprocess.run(
            prefix + list(arguments),
            env=environment,
            cwd=ROOT,
            check=check,
            text=True,
            capture_output=capture,
        )

    def url(service, port):
        address = compose("port", service, str(port)).stdout.strip()
        return "http://" + address

    def get_json(endpoint, **kwargs):
        response = requests.get(endpoint, timeout=30, **kwargs)
        response.raise_for_status()
        return response.json()

    results = {
        "project": project,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "checks": [],
    }
    for filename, value in (
        ("metrics-token", "isolated-smoke-metrics-token"),
        ("grafana-admin-password", "isolated-smoke-grafana-password"),
        ("postgres-exporter-password", "monitoring-test-only"),
    ):
        (ARTIFACTS / filename).write_text(value + "\n", newline="\n")
    (ARTIFACTS / "init-monitor.sql").write_text(
        "CREATE ROLE glado_monitor LOGIN PASSWORD 'monitoring-test-only';\nGRANT pg_monitor TO glado_monitor;\nALTER ROLE glado_monitor SET default_transaction_read_only = on;\n"
    )
    config = yaml.safe_load((ROOT / "monitoring/prometheus/prometheus.yml").read_text())
    config["global"].update(
        scrape_interval="5s", scrape_timeout="3s", evaluation_interval="5s"
    )
    config["global"]["external_labels"]["environment"] = "isolated-smoke"
    config["rule_files"].append("/etc/prometheus/smoke-rule.yml")
    (ARTIFACTS / "prometheus.yml").write_text(yaml.safe_dump(config))
    (ARTIFACTS / "smoke-rule.yml").write_text(
        yaml.safe_dump(
            {
                "groups": [
                    {
                        "name": "isolated-smoke",
                        "rules": [
                            {
                                "alert": "MonitoringSmokeAlert",
                                "expr": "vector(1)",
                                "labels": {"severity": "info"},
                                "annotations": {"summary": "Isolated smoke alert"},
                            }
                        ],
                    }
                ]
            }
        )
    )
    (ARTIFACTS / "host-targets.yml").write_text("[]\n")
    started = False
    try:
        compose("config", "--quiet")
        started = True
        with (ARTIFACTS / "startup.log").open("w", encoding="utf-8") as handle:
            subprocess.run(
                prefix + ["up", "-d", "--build", "--wait", "--wait-timeout", "600"],
                env=environment,
                cwd=ROOT,
                stdout=handle,
                stderr=subprocess.STDOUT,
                check=True,
            )
        api, prometheus, grafana, alertmanager = (
            url("web", 8000),
            url("prometheus", 9090),
            url("grafana", 3000),
            url("alertmanager", 9093),
        )
        credentials = {"Authorization": "Bearer isolated-smoke-metrics-token"}

        def query(expression):
            return get_json(prometheus + "/api/v1/query", params={"query": expression})[
                "data"
            ]["result"]

        def value(expression):
            values = query(expression)
            return float(values[0]["value"][1]) if values else 0

        assert requests.get(api + "/metrics/", timeout=10).status_code == 404
        results["checks"].append("metrics authentication")
        for _ in range(30):
            requests.get(api + "/api/frontend/auth/accounts/", timeout=10)
        response = requests.get(api + "/metrics/", headers=credentials, timeout=10)
        response.raise_for_status()
        samples = [
            sample
            for metric in text_string_to_metric_families(response.text)
            for sample in metric.samples
        ]
        assert (
            sum(
                sample.value
                for sample in samples
                if sample.name == "glado_http_requests_total"
            )
            >= 30
        )
        assert all(
            sample.labels.get("route") not in {"health/", "metrics/"}
            for sample in samples
        )
        results["checks"].append(
            "three-worker Gunicorn request aggregation and probe exclusion"
        )
        wait_for(
            lambda: len(query("up == 1")) >= 7 and not query("up == 0"),
            "all seven scrape targets are UP",
        )
        wait_for(
            lambda: value('pg_up{job="postgres"}') == 1
            and value('redis_up{job="redis"}') == 1,
            "PostgreSQL and Redis exporters",
        )
        wait_for(
            lambda: len(query('glado_celery_queue_workers{job="celery"} >= 1')) == 5
            and value('glado_celery_events_connected{job="celery"}') == 1,
            "live worker detected on all five queues",
        )
        results["checks"].extend(
            [
                "all scrape targets",
                "PostgreSQL exporter with pg_monitor role",
                "Redis exporter",
                "Celery worker inspection and event connection",
            ]
        )
        compose(
            "exec",
            "-T",
            "worker",
            "python",
            "-c",
            "from glado_project.celery import app; app.send_task('common.monitoring_smoke_success', queue='api'); app.send_task('common.monitoring_smoke_failure', queue='api')",
        )
        wait_for(
            lambda: value(
                'sum(glado_celery_tasks_total{status="failed",task_group="common"})'
            )
            >= 1
            and value(
                'sum(glado_celery_tasks_total{status="succeeded",task_group="common"})'
            )
            >= 1,
            "real task success and failure events",
        )
        wait_for(
            lambda: 0
            < value('time() - glado_beat_last_success_timestamp_seconds{job="celery"}')
            < 90,
            "real beat -> Redis -> API worker heartbeat",
        )
        wait_for(
            lambda: value('sum(glado_wb_responses_total{status="2xx"})') >= 1,
            "WB counters shared from worker via Redis",
        )
        results["checks"].extend(
            [
                "task success/failure events",
                "scheduled heartbeat",
                "WB counter aggregation",
            ]
        )
        auth = ("glado-admin", "isolated-smoke-grafana-password")
        def dashboards_ready():
            items = get_json(grafana + "/api/search", auth=auth)
            return len([item for item in items if item.get("uid", "").startswith("glado-")]) == 4

        wait_for(dashboards_ready, "Grafana dashboard provisioning", timeout=300)
        wait_for(
            lambda: get_json(grafana + "/api/datasources/uid/glado-prometheus/health", auth=auth)["status"] == "OK",
            "Grafana Prometheus datasource", timeout=300,
        )
        results["checks"].extend(
            [
                "four provisioned Grafana dashboards",
                "Grafana Prometheus datasource query",
            ]
        )
        wait_for(
            lambda: any(
                alert["labels"].get("alertname") == "MonitoringSmokeAlert"
                for alert in get_json(alertmanager + "/api/v2/alerts")
            ),
            "Prometheus -> Alertmanager alert delivery (disabled receiver)",
        )
        results["checks"].append("alert delivery without external notifications")
        # Recycling a web worker must preserve counters in the master directory.
        compose(
            "exec",
            "-T",
            "web",
            "python",
            "-c",
            "import os,signal,psutil; children=psutil.Process(1).children(); assert len(children)==3; os.kill(children[0].pid, signal.SIGTERM)",
        )
        response = requests.get(api + "/metrics/", headers=credentials, timeout=10)
        response.raise_for_status()
        samples = [
            sample
            for metric in text_string_to_metric_families(response.text)
            for sample in metric.samples
        ]
        assert (
            sum(
                sample.value
                for sample in samples
                if sample.name == "glado_http_requests_total"
            )
            >= 30
        )
        results["checks"].append("counter preservation after Gunicorn worker recycling")
        results["status"] = "passed"
        if pause_for_capture:
            signal=Path(pause_for_capture).resolve()
            signal.parent.mkdir(parents=True,exist_ok=True)
            signal.with_suffix(".json").write_text(json.dumps({"api":api,"prometheus":prometheus,"grafana":grafana,"alertmanager":alertmanager,"project":project}),encoding="utf-8")
            print("READY for video capture; waiting for the owned stop file.",flush=True)
            while not signal.exists():
                time.sleep(1)
    finally:
        if started:
            logs = compose("logs", "--no-color", "--tail", "100", check=False)
            (ARTIFACTS / "services.log").write_text(
                logs.stdout + logs.stderr, encoding="utf-8"
            )
            compose("down", "--volumes", "--remove-orphans")
        results.setdefault("status", "failed")
        results["finished_at"] = datetime.now(timezone.utc).isoformat()
        (ARTIFACTS / "results.json").write_text(
            json.dumps(results, indent=2) + "\n", encoding="utf-8"
        )
    print(
        f"PASS {len(results['checks'])} live monitoring checks; artifacts: {ARTIFACTS}"
    )


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pause-for-capture",help="Keep this isolated test project alive until the specified stop file exists")
    parser.add_argument("--resume-project",help="Resume an interrupted generated glado-monitoring-smoke-YYYYMMDDHHMMSS project")
    main(**vars(parser.parse_args()))
