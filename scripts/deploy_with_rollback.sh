#!/bin/sh

set -eu

COMPOSE_FILE="docker-compose.yml"
COMPOSE_ENV=".deploy.env"
APP_ENV=".env"
POSTGRES_ENV=".postgres.env"
VERIFY_TIMEOUT="${VERIFY_TIMEOUT:-300}"
rollback_available=0

log() {
    printf '%s\n' "$*"
}

compose() {
    docker compose -f "$COMPOSE_FILE" --env-file "$COMPOSE_ENV" "$@"
}

retry() {
    max_attempts="$1"
    shift
    attempt=1

    while ! "$@"; do
        if [ "$attempt" -ge "$max_attempts" ]; then
            log "Command failed after $attempt attempts: $*"
            return 1
        fi
        log "Command failed, retrying ($attempt/$max_attempts): $*"
        sleep $((attempt * 10))
        attempt=$((attempt + 1))
    done
}

cleanup_next_files() {
    rm -f "$COMPOSE_FILE.next" "$COMPOSE_ENV.next" "$APP_ENV.next" "$POSTGRES_ENV.next"
}

preserve_runtime_secret() {
    key="$1"
    [ -f "$APP_ENV" ] || return 0
    grep -q "^${key}=.." "$APP_ENV.next" && return 0

    existing_line="$(grep -m 1 "^${key}=.." "$APP_ENV" || true)"
    [ -n "$existing_line" ] || return 0

    # APP_STG remains the source of truth, but an older GitLab variable must not
    # silently erase runtime-only monitoring credentials during a deployment.
    sed -i "/^${key}=/d" "$APP_ENV.next"
    printf '\n%s\n' "$existing_line" >> "$APP_ENV.next"
}

backup_previous_release() {
    if [ ! -f "$COMPOSE_FILE" ] || [ ! -f "$COMPOSE_ENV" ] || [ ! -f "$APP_ENV" ]; then
        return
    fi

    cp -f "$COMPOSE_FILE" "$COMPOSE_FILE.previous"
    cp -f "$COMPOSE_ENV" "$COMPOSE_ENV.previous"
    cp -f "$APP_ENV" "$APP_ENV.previous"
    rm -f "$POSTGRES_ENV.previous"
    [ ! -f "$POSTGRES_ENV" ] || cp -f "$POSTGRES_ENV" "$POSTGRES_ENV.previous"
    rollback_available=1
}

show_diagnostics() {
    log "Deployment diagnostics:"
    compose ps --all || true
    compose logs --no-color --tail=200 db redis web worker-api worker-stats worker-automation worker-browser worker-long beat postgres-backup postgres-restore-check postgres-backup-offsite || true
    df -h || true
    df -i || true
    docker system df || true
}

rollback() {
    if [ "$rollback_available" -ne 1 ]; then
        log "Rollback is unavailable because no complete previous deployment was found."
        return 1
    fi

    log "Deployment failed; restoring the previous backend release."
    cp -f "$COMPOSE_FILE.previous" "$COMPOSE_FILE"
    cp -f "$COMPOSE_ENV.previous" "$COMPOSE_ENV"
    cp -f "$APP_ENV.previous" "$APP_ENV"

    if [ -f "$POSTGRES_ENV.previous" ]; then
        cp -f "$POSTGRES_ENV.previous" "$POSTGRES_ENV"
    else
        rm -f "$POSTGRES_ENV"
    fi

    chmod 600 "$COMPOSE_ENV" "$APP_ENV"
    [ ! -f "$POSTGRES_ENV" ] || chmod 600 "$POSTGRES_ENV"

    compose config --quiet
    compose up -d --remove-orphans --wait --wait-timeout "$VERIFY_TIMEOUT"
    compose ps
    log "Previous backend release has been restored."
}

trap cleanup_next_files EXIT

test -n "${BACKEND_IMAGE:-}" || {
    log "BACKEND_IMAGE is required"
    exit 1
}
test -n "${BACKEND_BROWSER_IMAGE:-}" || {
    log "BACKEND_BROWSER_IMAGE is required"
    exit 1
}
test -f "$COMPOSE_FILE.next" || {
    log "$COMPOSE_FILE.next is required"
    exit 1
}
test -f "$APP_ENV.next" || {
    log "$APP_ENV.next is required"
    exit 1
}

preserve_runtime_secret METRICS_TOKEN
preserve_runtime_secret SENTRY_DSN

for key in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD; do
    grep -q "^${key}=" "$APP_ENV.next" || {
        log "$APP_ENV.next does not contain $key"
        exit 1
    }
done

grep -E '^(POSTGRES_DB|POSTGRES_USER|POSTGRES_PASSWORD)=' "$APP_ENV.next" > "$POSTGRES_ENV.next"
grep -E '^(BACKUP_RETENTION_DAYS|BACKUP_INTERVAL_SECONDS|BACKUP_MAX_AGE_SECONDS|RESTORE_CHECK_INTERVAL_SECONDS|RESTORE_CHECK_MAX_AGE_SECONDS)=' "$APP_ENV.next" >> "$POSTGRES_ENV.next" || true
for key in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD; do
    grep -q "^${key}=" "$POSTGRES_ENV.next"
done
printf 'BACKEND_IMAGE=%s\n' "$BACKEND_IMAGE" > "$COMPOSE_ENV.next"
printf 'BACKEND_BROWSER_IMAGE=%s\n' "$BACKEND_BROWSER_IMAGE" >> "$COMPOSE_ENV.next"
chmod 600 "$COMPOSE_ENV.next" "$APP_ENV.next" "$POSTGRES_ENV.next"

audit_sentry_arg=""
if grep -q '^SENTRY_DSN=..' "$APP_ENV.next"; then
    audit_sentry_arg="--require-sentry"
fi

BACKEND_ENV_PATH="$APP_ENV.next" POSTGRES_ENV_PATH="$POSTGRES_ENV.next" \
    docker compose -f "$COMPOSE_FILE.next" --env-file "$COMPOSE_ENV.next" config --quiet
BACKEND_ENV_PATH="$APP_ENV.next" POSTGRES_ENV_PATH="$POSTGRES_ENV.next" \
    retry 3 docker compose -f "$COMPOSE_FILE.next" --env-file "$COMPOSE_ENV.next" pull

backup_previous_release

status=0
if mv -f "$COMPOSE_FILE.next" "$COMPOSE_FILE" && \
   mv -f "$COMPOSE_ENV.next" "$COMPOSE_ENV" && \
   mv -f "$APP_ENV.next" "$APP_ENV" && \
   mv -f "$POSTGRES_ENV.next" "$POSTGRES_ENV" && \
   chmod 600 "$COMPOSE_ENV" "$APP_ENV" "$POSTGRES_ENV" && \
   compose up -d --remove-orphans --wait --wait-timeout "$VERIFY_TIMEOUT" && \
   compose exec -T web python manage.py audit_production_config $audit_sentry_arg && \
   compose exec -T web python manage.py check --deploy; then
    compose ps
    docker image prune -af
    exit 0
else
    status=$?
fi

show_diagnostics
rollback || true
exit "$status"
