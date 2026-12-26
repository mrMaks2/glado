#!/bin/sh
set -eu

backup_dir="${BACKUP_DIR:-/backups}"
retention_days="${BACKUP_RETENTION_DAYS:-14}"
database="${POSTGRES_DB:-${DB_NAME:-}}"
username="${POSTGRES_USER:-${DB_USER:-}}"

case "$backup_dir" in
    /backups|/backups/*) ;;
    *) echo "BACKUP_DIR must be /backups or a child directory" >&2; exit 2 ;;
esac
test -n "$database" || { echo "POSTGRES_DB or DB_NAME is required" >&2; exit 2; }
test -n "$username" || { echo "POSTGRES_USER or DB_USER is required" >&2; exit 2; }

export PGPASSWORD="${POSTGRES_PASSWORD:-${DB_PASSWORD:-}}"
host="${PGHOST:-db}"
port="${PGPORT:-5432}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$backup_dir/${database}_${timestamp}.dump"
temporary="$target.partial"

umask 077
mkdir -p "$backup_dir"
rm -f "$temporary"
trap 'rm -f "$temporary"' EXIT HUP INT TERM

pg_isready -h "$host" -p "$port" -U "$username" -d "$database" >/dev/null
pg_dump \
    --host "$host" \
    --port "$port" \
    --username "$username" \
    --dbname "$database" \
    --format custom \
    --compress 6 \
    --no-owner \
    --no-privileges \
    --file "$temporary"
pg_restore --list "$temporary" >/dev/null
mv "$temporary" "$target"
sha256sum "$target" > "$target.sha256"
trap - EXIT HUP INT TERM

find "$backup_dir" -type f \( -name '*.dump' -o -name '*.dump.sha256' \) -mtime "+$retention_days" -delete
echo "PostgreSQL backup verified: $target"
