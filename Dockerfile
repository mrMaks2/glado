FROM python:3.11-slim-bookworm AS app-base

WORKDIR /app

RUN set -eux; \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources; \
    installed=0; \
    for attempt in 1 2 3; do \
        if apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=30 update \
            && apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=30 install -y --no-install-recommends --fix-missing \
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

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

ARG PIP_INDEX_URL=https://pypi.org/simple

COPY requirements.txt .

RUN set -eux; \
    installed=0; \
    for attempt in 1 2 3; do \
        if pip install \
            --root-user-action=ignore \
            --index-url "$PIP_INDEX_URL" \
            --retries 5 \
            --timeout 30 \
            -r requirements.txt; then \
            installed=1; \
            break; \
        fi; \
        echo "PyPI unavailable, retrying dependency installation ($attempt/3)" >&2; \
        sleep "$((attempt * 10))"; \
    done; \
    test "$installed" = 1; \
    rm -rf /root/.cache/pip

COPY . .

RUN mkdir -p /app/staticfiles /app/media \
    && chmod +x /app/entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "glado_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]

# Chromium lives only in the image used by DOM/browser queues. Web, beat and
# regular workers stay smaller and expose a considerably smaller attack surface.
FROM app-base AS browser

RUN set -eux; \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources; \
    apt-get -o Acquire::Retries=5 update; \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends chromium fonts-liberation; \
    rm -rf /var/lib/apt/lists/*

ENV CHROME_PATH=/usr/bin/chromium
ENV WB_PRICE_SOURCE=dom

FROM app-base AS runtime
