FROM python:3.11-slim

WORKDIR /app

# Объединяем RUN команды и устанавливаем только необходимое
RUN apt-get update && apt-get install -y \
    libpq-dev \
    gcc \
    gettext \
    netcat-openbsd \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Копируем requirements первыми для лучшего кэширования
COPY requirements.txt .

# Устанавливаем CPU-версию PyTorch для экономии места
RUN pip install --no-cache-dir --upgrade pip &&

# Устанавливаем остальные зависимости
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt

# Копируем остальные файлы
COPY . .

# Создаем директории и настраиваем entrypoint
RUN mkdir -p migrations && \
    chmod +x entrypoint.sh

# Collectstatic (можно вынести в entrypoint для продакшена)
RUN python manage.py collectstatic --noinput

# Используем entrypoint для миграций
CMD ["gunicorn", "crm_project.wsgi:application", "--bind", "0.0.0.0:8000"]