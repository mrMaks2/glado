#!/bin/sh

set -eu

# Only Gunicorn uses file-backed metrics. A fresh directory per master startup
# prevents old counters surviving a restart. mktemp avoids deleting user paths.
if [ "${1:-}" = "gunicorn" ]; then
  PROMETHEUS_MULTIPROC_DIR="$(mktemp -d /tmp/glado-prometheus.XXXXXX)"
  export PROMETHEUS_MULTIPROC_DIR
fi

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "Waiting for database ${DB_HOST:-db}:${DB_PORT:-5432}..."
  while ! nc -z "${DB_HOST:-db}" "${DB_PORT:-5432}"; do
    sleep 1
  done

  echo "Applying database migrations..."
  python manage.py migrate --noinput
fi

if [ "${RUN_COLLECTSTATIC:-false}" = "true" ]; then
  echo "Collecting static files..."
  python manage.py collectstatic --noinput
fi

exec "$@"
