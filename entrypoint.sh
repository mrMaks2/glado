#!/bin/bash

set -e  # Выход при ошибке

# Ожидание доступности базы данных
echo "Waiting for database..."
while ! nc -z db 5432; do
  sleep 1
done
echo "Database started"

# Проверка доступности БД через Django
echo "Checking database connection..."
until python manage.py check --database default 2>/dev/null; do
  echo "Database not ready, waiting..."
  sleep 2
done

# Создание миграций только если есть изменения
echo "Checking for migrations..."
python manage.py makemigrations --check --dry-run || {
  echo "Creating migrations..."
  python manage.py makemigrations
}

# Применение миграций
echo "Applying migrations..."
python manage.py migrate

# Запуск основного процесса
echo "Starting application..."
exec "$@"