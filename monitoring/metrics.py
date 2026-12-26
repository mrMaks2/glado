"""HTTP RED metrics with bounded labels and Gunicorn multiprocess support."""

import os
import time

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)

REQUESTS = Counter(
    "glado_http_requests_total",
    "Completed Django requests.",
    ("method", "route", "status"),
)
DURATION = Histogram(
    "glado_http_request_duration_seconds",
    "Django response generation latency (excludes streaming body).",
    ("method", "route"),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
PROBE_PATHS = {"/metrics/", "/health/", "/readiness/"}


def exposition():
    registry = REGISTRY
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    return generate_latest(registry), CONTENT_TYPE_LATEST


class PrometheusMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path in PROBE_PATHS:
            return self.get_response(request)
        started = time.monotonic()
        response = self.get_response(request)
        match = getattr(request, "resolver_match", None)
        # Never label by raw path, query, user, cabinet, SKU or exception text.
        route = (match.route if match else None) or "unmatched"
        method = (
            request.method
            if request.method
            in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
            else "OTHER"
        )
        REQUESTS.labels(method, route, str(response.status_code)).inc()
        DURATION.labels(method, route).observe(time.monotonic() - started)
        return response
