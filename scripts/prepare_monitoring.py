"""Prepare private local files; never starts services or connects Telegram.

Existing secrets and runtime.env are preserved. No production env files change.
"""

import argparse
import os
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def prepare(mode="local", app_project=None, host=False, database="glado"):
    project = app_project or ("glado" if mode == "local" else "backend")
    for value in (project, database):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(
                "Project and database names may only contain letters, numbers, underscores and hyphens"
            )
    private = ROOT / "monitoring" / "secrets"
    generated = ROOT / "monitoring" / "generated"
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    generated.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in (
        "metrics-token",
        "grafana-admin-password",
        "postgres-exporter-password",
    ):
        path = private / name
        if not path.exists():
            # A private 0700 parent protects host access; 0644 files are readable
            # by the non-root container users through individual read-only binds.
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(secrets.token_urlsafe(36) + "\n")
            path.chmod(0o644)
    template = (ROOT / "monitoring/prometheus/prometheus.yml").read_text(
        encoding="utf-8"
    )
    environment = "local" if mode == "local" else "stage"
    (generated / "prometheus.yml").write_text(
        template.replace("environment: local", f"environment: {environment}"),
        encoding="utf-8",
    )
    (generated / "host-targets.yml").write_text(
        "- targets: [node-exporter:9100]\n" if host else "[]\n", encoding="utf-8"
    )
    runtime = generated / "runtime.env"
    if not runtime.exists():
        network = f"{project}_app-network" if mode == "local" else "glado-stage-network"
        runtime.write_text(
            f"MONITORING_APP_NETWORK={network}\n"
            f"MONITORING_POSTGRES_URI=db:5432/{database}?sslmode=disable\n"
            "MONITORING_BROKER_URL=redis://redis:6379/0\n"
            "MONITORING_REDIS_URL=redis://redis:6379\n"
            f"MONITORING_BACKUP_VOLUME={project}_postgres_backups\n"
            f"MONITORING_RESTORE_VOLUME={project}_restore_check_state\n"
            f"MONITORING_OFFSITE_VOLUME={project}_offsite_backup_state\n",
            encoding="utf-8",
        )
    print(f"Prepared {generated}; existing secrets/runtime.env preserved.")
    print(
        "Telegram is disabled. Start services explicitly using monitoring/README.txt."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "stage"), default="local")
    parser.add_argument("--app-project")
    parser.add_argument("--database", default="glado")
    parser.add_argument(
        "--host",
        action="store_true",
        help="Enable node-exporter discovery (Linux VM only)",
    )
    prepare(**vars(parser.parse_args()))
