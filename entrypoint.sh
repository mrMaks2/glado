#!/bin/sh

set -eu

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
