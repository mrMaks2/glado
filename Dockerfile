FROM python:3.11-slim-bookworm

WORKDIR /app

RUN set -eux; \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources; \
    installed=0; \
    for attempt in 1 2 3; do \
        if apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=30 update \
            && apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=30 install -y --no-install-recommends --fix-missing \
                chromium \
                fonts-liberation \
                gettext \
                netcat-openbsd; then \
            installed=1; \
            break; \
        fi; \
        rm -rf /var/lib/apt/lists/*; \
        sleep "$((attempt * 5))"; \
    done; \
    test "$installed" = 1; \
    rm -rf /var/lib/apt/lists/*; \
    apt-get clean

ENV CHROME_PATH=/usr/bin/chromium
ENV WB_PRICE_SOURCE=dom
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --root-user-action=ignore -r requirements.txt

COPY . .

RUN mkdir -p /app/staticfiles /app/media \
    && chmod +x /app/entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "glado_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]
