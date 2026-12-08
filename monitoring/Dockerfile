FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY monitoring/requirements-exporter.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin exporter
COPY monitoring /app/monitoring
USER 10001:10001
ENTRYPOINT ["python", "-m", "monitoring.celery_exporter"]
