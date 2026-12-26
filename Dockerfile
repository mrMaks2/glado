FROM python:3.11-slim-bookworm AS dependencies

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
ARG PIP_FALLBACK_INDEX_URLS="https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple https://mirrors.aliyun.com/pypi/simple"

COPY requirements.txt .
COPY scripts/install_python_dependencies.sh /usr/local/bin/install-python-dependencies

RUN PIP_INDEX_URL="$PIP_INDEX_URL" \
    PIP_FALLBACK_INDEX_URLS="$PIP_FALLBACK_INDEX_URLS" \
    sh /usr/local/bin/install-python-dependencies requirements.txt \
    && \
    rm -rf /root/.cache/pip

FROM dependencies AS browser-dependencies

RUN set -eux; \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources; \
    apt-get -o Acquire::Retries=5 update; \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends chromium fonts-liberation; \
    rm -rf /var/lib/apt/lists/*

FROM dependencies AS app-base

COPY . .

RUN mkdir -p /app/staticfiles /app/media \
    && chmod +x /app/entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "glado_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]

FROM browser-dependencies AS browser

COPY . .

RUN mkdir -p /app/staticfiles /app/media \
    && chmod +x /app/entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "glado_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]

COPY --chmod=755 scripts/container_chromium.sh /usr/local/bin/glado-chromium
ENV CHROME_PATH=/usr/local/bin/glado-chromium
ENV WB_PRICE_SOURCE=dom

FROM app-base AS runtime
