#!/bin/sh
set -u

check_dir="${RESTORE_CHECK_DIR:-/restore-check}"
interval="${RESTORE_CHECK_INTERVAL_SECONDS:-604800}"
mkdir -p "$check_dir"

while true; do
    if sh /opt/glado/verify_postgres_restore.sh; then
        date -u +%s > "$check_dir/.last_success"
        rm -f "$check_dir/.last_failure"
    else
        status=$?
        printf '%s %s\n' "$(date -u +%s)" "$status" > "$check_dir/.last_failure"
        echo "PostgreSQL restore verification failed with status $status" >&2
    fi
    sleep "$interval"
done
