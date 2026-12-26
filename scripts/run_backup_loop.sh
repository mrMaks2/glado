#!/bin/sh
set -u

backup_dir="${BACKUP_DIR:-/backups}"
interval="${BACKUP_INTERVAL_SECONDS:-86400}"

while true; do
    if sh /opt/glado/backup_postgres.sh; then
        date -u +%s > "$backup_dir/.last_success"
        rm -f "$backup_dir/.last_failure"
    else
        status=$?
        printf '%s %s\n' "$(date -u +%s)" "$status" > "$backup_dir/.last_failure"
        echo "PostgreSQL backup failed with status $status" >&2
    fi
    sleep "$interval"
done
