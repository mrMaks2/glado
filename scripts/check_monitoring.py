"""Validate monitoring configs, templates, dashboards and meaningful alert cases.

Usage: python scripts/check_monitoring.py --promtool /path/to/promtool --amtool /path/to/amtool
Install the optional monitoring/requirements-checks.txt first.
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def run(*arguments):
    subprocess.run([str(value) for value in arguments], check=True, cwd=ROOT)


def validate(promtool, amtool):
    with tempfile.TemporaryDirectory(prefix="glado-monitoring-check-") as temporary:
        temp = Path(temporary)
        config = yaml.safe_load(
            (ROOT / "monitoring/prometheus/prometheus.yml").read_text()
        )
        config["rule_files"] = [str(ROOT / "monitoring/prometheus/rules/*.yml")]
        credential = temp / "test-token"
        credential.write_text("validation-only-token")
        config["scrape_configs"][0]["authorization"]["credentials_file"] = str(
            credential
        )
        discovery = temp / "host-targets.yml"
        discovery.write_text("[]")
        config["scrape_configs"][-1]["file_sd_configs"][0]["files"] = [str(discovery)]
        destination = temp / "prometheus.yml"
        destination.write_text(yaml.safe_dump(config))
        run(promtool, "check", "config", destination)
        for filename in ("alertmanager.yml", "alertmanager.telegram.yml.example"):
            config = yaml.safe_load(
                (ROOT / "monitoring/alertmanager" / filename).read_text()
            )
            config["templates"] = [
                str(ROOT / "monitoring/alertmanager/templates/*.tmpl")
            ]
            if "telegram" in filename:
                config["receivers"][1]["telegram_configs"][0]["bot_token_file"] = str(
                    credential
                )
            destination = temp / filename
            destination.write_text(yaml.safe_dump(config))
            run(amtool, "check-config", destination)

        # Render the actual Telegram HTML without contacting Telegram.
        template_data = temp / "template-data.json"
        template_data.write_text(
            json.dumps(
                {
                    "Status": "firing",
                    "Alerts": [
                        {
                            "Status": "firing",
                            "Labels": {"severity": "warning", "queue": "api"},
                            "Annotations": {
                                "summary": f"test-alert-{index}",
                                "description": "<script>unsafe</script>",
                                "runbook": "monitoring/RUNBOOK.txt",
                            },
                        }
                        for index in range(7)
                    ],
                }
            )
        )
        rendered = subprocess.run(
            [
                str(amtool),
                "template",
                "render",
                "--template.glob="
                + str(ROOT / "monitoring/alertmanager/templates/*.tmpl"),
                '--template.text={{ template "glado.telegram" . }}',
                "--template.type=html",
                "--template.data=" + str(template_data),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "&lt;script&gt;" in rendered.stdout and "<script>" not in rendered.stdout
        assert (
            "test-alert-4" in rendered.stdout and "test-alert-5" not in rendered.stdout
        )
        print(
            "Validated Telegram HTML escaping and five-alert message limit (no delivery)."
        )

        expressions = []
        for path in sorted((ROOT / "monitoring/grafana/dashboards").glob("*.json")):
            dashboard = json.loads(path.read_text(encoding="utf-8"))
            for panel in dashboard["panels"]:
                for target in panel.get("targets", []):
                    expression = target["expr"].replace("$__rate_interval", "5m")
                    expressions.append(
                        {
                            "record": f"dashboard_expression_{len(expressions)}",
                            "expr": expression,
                        }
                    )
        destination = temp / "dashboard-expressions.yml"
        destination.write_text(
            yaml.safe_dump({"groups": [{"name": "dashboards", "rules": expressions}]})
        )
        run(promtool, "check", "rules", destination)

        rule_path = ROOT / "monitoring/prometheus/rules/glado.yml"
        groups = yaml.safe_load(rule_path.read_text())["groups"]
        alerts = {
            rule["alert"]: rule
            for group in groups
            for rule in group["rules"]
            if "alert" in rule
        }

        def expected(name, labels):
            rule = alerts[name]
            annotations = dict(rule["annotations"])
            for label, value in labels.items():
                annotations = {
                    key: text.replace("{{ $labels." + label + " }}", value)
                    for key, text in annotations.items()
                }
            return {
                "exp_labels": {**rule["labels"], **labels},
                "exp_annotations": annotations,
            }

        queue = 'glado_celery_queue_workers{job="celery",instance="exporter:9808",queue="api"}'
        tests = [
            {
                "interval": "1m",
                "input_series": [{"series": queue, "values": "0+0x10"}],
                "alert_rule_test": [
                    {
                        "alertname": "CeleryQueueWithoutWorkers",
                        "eval_time": "2m",
                        "exp_alerts": [],
                    },
                    {
                        "alertname": "CeleryQueueWithoutWorkers",
                        "eval_time": "4m",
                        "exp_alerts": [
                            expected(
                                "CeleryQueueWithoutWorkers",
                                {
                                    "job": "celery",
                                    "instance": "exporter:9808",
                                    "queue": "api",
                                },
                            )
                        ],
                    },
                ],
            },
            {
                "interval": "1m",
                "input_series": [{"series": queue, "values": "1+0x20"}],
                "alert_rule_test": [
                    {
                        "alertname": "CeleryQueueWithoutWorkers",
                        "eval_time": "15m",
                        "exp_alerts": [],
                    },
                ],
            },
            {
                "interval": "1m",
                "input_series": [
                    {
                        "series": 'glado_http_requests_total{job="glado-api",status="200"}',
                        "values": "0+300x20",
                    },
                    {
                        "series": 'glado_http_requests_total{job="glado-api",status="500"}',
                        "values": "0+100x20",
                    },
                ],
                "alert_rule_test": [
                    {
                        "alertname": "ApiHighErrorRate",
                        "eval_time": "15m",
                        "exp_alerts": [expected("ApiHighErrorRate", {})],
                    }
                ],
            },
            {
                "interval": "1m",
                "input_series": [
                    {
                        "series": 'glado_http_requests_total{job="glado-api",status="200"}',
                        "values": "0+1x20",
                    },
                    {
                        "series": 'glado_http_requests_total{job="glado-api",status="500"}',
                        "values": "0+1x20",
                    },
                ],
                "alert_rule_test": [
                    {
                        "alertname": "ApiHighErrorRate",
                        "eval_time": "15m",
                        "exp_alerts": [],
                    }
                ],
            },
            {
                "interval": "1m",
                "input_series": [
                    {
                        "series": 'glado_backup_last_success_timestamp_seconds{job="celery",kind="offsite"}',
                        "values": "-200000+0x30",
                    },
                    {
                        "series": 'glado_backup_enabled{job="celery",kind="offsite"}',
                        "values": "0+0x30",
                    },
                ],
                "alert_rule_test": [
                    {"alertname": "BackupStale", "eval_time": "20m", "exp_alerts": []}
                ],
            },
            {
                "interval": "1m",
                "input_series": [
                    {
                        "series": 'glado_backup_last_success_timestamp_seconds{job="celery",kind="postgres"}',
                        "values": "-200000+0x30",
                    },
                    {
                        "series": 'glado_backup_enabled{job="celery",kind="postgres"}',
                        "values": "1+0x30",
                    },
                ],
                "alert_rule_test": [
                    {
                        "alertname": "BackupStale",
                        "eval_time": "20m",
                        "exp_alerts": [
                            expected(
                                "BackupStale", {"job": "celery", "kind": "postgres"}
                            )
                        ],
                    }
                ],
            },
        ]
        destination = temp / "rule-tests.yml"
        destination.write_text(
            yaml.safe_dump(
                {
                    "rule_files": [str(rule_path)],
                    "evaluation_interval": "30s",
                    "tests": tests,
                }
            )
        )
        run(promtool, "test", "rules", destination)
        print(
            f"Validated {len(expressions)} dashboard expressions and {len(tests)} alert scenarios."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promtool", default=shutil.which("promtool"))
    parser.add_argument("--amtool", default=shutil.which("amtool"))
    arguments = parser.parse_args()
    if not arguments.promtool or not arguments.amtool:
        parser.error(
            "Both promtool and amtool are required (use the versions pinned in Docker Compose)"
        )
    validate(arguments.promtool, arguments.amtool)
