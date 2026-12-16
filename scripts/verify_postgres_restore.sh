#!/bin/sh
set -eu

backup_dir="${BACKUP_DIR:-/backups}"
database="${POSTGRES_DB:-${DB_NAME:-}}"
username="${POSTGRES_USER:-${DB_USER:-}}"
host="${PGHOST:-db}"
port="${PGPORT:-5432}"

case "$backup_dir" in
    /backups|/backups/*) ;;
    *) echo "BACKUP_DIR must be /backups or a child directory" >&2; exit 2 ;;
esac
test -n "$database" || { echo "POSTGRES_DB or DB_NAME is required" >&2; exit 2; }
test -n "$username" || { echo "POSTGRES_USER or DB_USER is required" >&2; exit 2; }

restore_database="${RESTORE_TEST_DATABASE:-${database}_restore_check}"
case "$restore_database" in
    *_restore_check) ;;
    *) echo "RESTORE_TEST_DATABASE must end with _restore_check" >&2; exit 2 ;;
esac

latest="$(find "$backup_dir" -maxdepth 1 -type f -name '*.dump' | sort | tail -n 1)"
test -n "$latest" || { echo "No backup archive found in $backup_dir" >&2; exit 3; }
test -f "$latest.sha256" || { echo "Checksum is missing for $latest" >&2; exit 3; }
(cd "$backup_dir" && sha256sum -c "$(basename "$latest").sha256")

export PGPASSWORD="${POSTGRES_PASSWORD:-${DB_PASSWORD:-}}"
cleanup() {
    dropdb --host "$host" --port "$port" --username "$username" --if-exists --force "$restore_database" >/dev/null 2>&1 || true
}
trap cleanup EXIT HUP INT TERM

cleanup
createdb --host "$host" --port "$port" --username "$username" "$restore_database"
pg_restore \
    --host "$host" \
    --port "$port" \
    --username "$username" \
    --dbname "$restore_database" \
    --exit-on-error \
    --no-owner \
    --no-privileges \
    "$latest"
django_migrations_table="$(psql \
    --host "$host" \
    --port "$port" \
    --username "$username" \
    --dbname "$restore_database" \
    --tuples-only \
    --no-align \
    --command "SELECT to_regclass('public.django_migrations');")"
if [ -n "$django_migrations_table" ]; then
    psql \
        --host "$host" \
        --port "$port" \
        --username "$username" \
        --dbname "$restore_database" \
        --tuples-only \
        --command 'SELECT COUNT(*) FROM django_migrations;' >/dev/null
fi
if [ "${RESTORE_KEEP_DATABASE:-false}" = "true" ]; then
    # Explicit disposable drill mode: caller must verify application data and
    # drop this *_restore_check database afterwards. Never used by the loop.
    trap - EXIT HUP INT TERM
fi
echo "Restore verification succeeded for $latest"
