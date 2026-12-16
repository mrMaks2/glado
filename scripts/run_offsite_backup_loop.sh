#!/bin/sh
set -u

state_dir="${OFFSITE_BACKUP_STATE_DIR:-/offsite-state}"
interval="${BACKUP_OFFSITE_INTERVAL_SECONDS:-86400}"
mkdir -p "$state_dir"

while true; do
    if [ "${BACKUP_OFFSITE_ENABLED:-false}" != "true" ]; then
        date -u +%s > "$state_dir/.disabled"
        sleep "$interval"
        continue
    fi

    # Enabling off-site copies must clear an old disabled marker even if the
    # first copy fails; health checks and monitoring must then report failure.
    rm -f "$state_dir/.disabled"

    export RCLONE_CONFIG_GLADO_TYPE=s3
    export RCLONE_CONFIG_GLADO_PROVIDER=Other
    export RCLONE_CONFIG_GLADO_ENDPOINT="${S3_ENDPOINT_URL:-https://storage.yandexcloud.net}"
    export RCLONE_CONFIG_GLADO_REGION="${S3_REGION_NAME:-ru-central1}"
    export RCLONE_CONFIG_GLADO_ACCESS_KEY_ID="${S3_ACCESS_KEY_ID:-}"
    export RCLONE_CONFIG_GLADO_SECRET_ACCESS_KEY="${S3_SECRET_ACCESS_KEY:-}"

    if [ -z "${BACKUP_OFFSITE_BUCKET:-}" ]; then
        printf '%s missing_bucket\n' "$(date -u +%s)" > "$state_dir/.last_failure"
        echo "BACKUP_OFFSITE_BUCKET is required when off-site backups are enabled" >&2
    elif [ -z "${BACKUP_CRYPT_PASSWORD:-}" ] || [ -z "${BACKUP_CRYPT_SALT:-}" ]; then
        printf '%s missing_encryption_key\n' "$(date -u +%s)" > "$state_dir/.last_failure"
        echo "Client-side backup encryption keys are required" >&2
    else
        export RCLONE_CONFIG_ENCRYPTED_TYPE=crypt
        export RCLONE_CONFIG_ENCRYPTED_REMOTE="glado:${BACKUP_OFFSITE_BUCKET}/${BACKUP_OFFSITE_PREFIX:-postgres}"
        export RCLONE_CONFIG_ENCRYPTED_PASSWORD="$BACKUP_CRYPT_PASSWORD"
        export RCLONE_CONFIG_ENCRYPTED_PASSWORD2="$BACKUP_CRYPT_SALT"
        if rclone copy /backups encrypted: \
        --include '*.dump' \
        --include '*.dump.sha256' \
        --checksum \
        --immutable \
        --retries 5 \
        --low-level-retries 10; then
        date -u +%s > "$state_dir/.last_success"
        rm -f "$state_dir/.last_failure" "$state_dir/.disabled"
        else
            status=$?
            printf '%s %s\n' "$(date -u +%s)" "$status" > "$state_dir/.last_failure"
            echo "Off-site PostgreSQL backup copy failed with status $status" >&2
        fi
    fi
    sleep "$interval"
done
