import hmac
from datetime import timedelta

import redis
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views import View

from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet, SyncState
from monitoring.release_health import release_health
from workspaces.models import AutomationPolicy, AutomationRun, NotificationDelivery


class HealthView(View):
    def get(self, request):
        payload = {"status": "ok"}
        release = getattr(settings, "APP_RELEASE", "")
        if release:
            payload["release"] = release
        return JsonResponse(payload)


class ReadinessView(View):
    def get(self, request):
        checks = {}
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                checks["database"] = cursor.fetchone()[0] == 1
        except DatabaseError:
            checks["database"] = False
        try:
            cache_key = "readiness-probe"
            cache.set(cache_key, "ok", 10)
            checks["cache"] = cache.get(cache_key) == "ok"
        except (redis.RedisError, ConnectionError, OSError, ValueError):
            checks["cache"] = False
        ready = all(checks.values())
        return JsonResponse({"status": "ready" if ready else "unavailable", "checks": checks}, status=200 if ready else 503)


def _queue_lengths():
    try:
        from glado_project.celery import app
        from monitoring.broker import client, queue_lengths
        with client() as connection:
            return queue_lengths(connection, app.conf.broker_transport_options)
    except (redis.RedisError, OSError, ValueError):
        return {queue: -1 for queue in ("api", "stats", "automation", "browser", "long")}


def _business_metrics():
    now = timezone.now()
    stale_sync_cutoff = now - timedelta(hours=settings.CABINET_STALE_AFTER_HOURS)
    automation_cutoff = now - timedelta(hours=2)
    recent_applied_runs = AutomationRun.objects.filter(
        policy_id=OuterRef("pk"),
        status="applied",
        created_at__gte=automation_cutoff,
    )
    stale_automations = (
        AutomationPolicy.objects.filter(kill_switch=False)
        .annotate(has_recent_run=Exists(recent_applied_runs))
        .filter(has_recent_run=False)
        .count()
    )
    lines = [
        "# HELP glado_sync_errors Current failed synchronization states.",
        "# TYPE glado_sync_errors gauge",
        f"glado_sync_errors {SyncState.objects.filter(status='error').count()}",
        "# HELP glado_active_cabinets Active marketplace cabinets.",
        "# TYPE glado_active_cabinets gauge",
        f"glado_active_cabinets {MarketplaceCabinet.objects.filter(is_active=True).count()}",
        "# HELP glado_automation_kill_switches Automation policies stopped by their kill switch.",
        "# TYPE glado_automation_kill_switches gauge",
        f"glado_automation_kill_switches {AutomationPolicy.objects.filter(kill_switch=True).count()}",
        "# HELP glado_notification_delivery_errors Failed notification deliveries.",
        "# TYPE glado_notification_delivery_errors gauge",
        f"glado_notification_delivery_errors {NotificationDelivery.objects.filter(status='error').count()}",
        "# HELP glado_stale_cabinets Active cabinets outside the configured synchronization freshness window.",
        "# TYPE glado_stale_cabinets gauge",
        f"glado_stale_cabinets {MarketplaceCabinet.objects.filter(is_active=True).filter(Q(last_synced_at__lte=stale_sync_cutoff) | Q(last_synced_at__isnull=True, created_at__lte=stale_sync_cutoff)).count()}",
        "# HELP glado_stale_automations Enabled automation policies without an applied run in the last two hours.",
        "# TYPE glado_stale_automations gauge",
        f"glado_stale_automations {stale_automations}",
        "# HELP glado_token_auth_errors Active tokens with a recorded authorization error.",
        "# TYPE glado_token_auth_errors gauge",
        f"glado_token_auth_errors {UserWBToken.objects.filter(is_active=True, deleted_at__isnull=True).exclude(last_auth_error='').count()}",
        "# HELP glado_sentry_configured Whether server error reporting is configured.",
        "# TYPE glado_sentry_configured gauge",
        f"glado_sentry_configured {1 if settings.SENTRY_DSN else 0}",
        "# HELP glado_celery_queue_length Number of messages waiting in a Celery queue; -1 means unavailable.",
        "# TYPE glado_celery_queue_length gauge",
    ]
    for metric, value in release_health(now, settings.EXTERNAL_MONTHLY_BUDGET_KOPECKS).items():
        lines.extend([f"# TYPE {metric} gauge", f"{metric} {value}"])
    lines.extend(
        f'glado_celery_queue_length{{queue="{queue}"}} {length}'
        for queue, length in _queue_lengths().items()
    )
    return "\n".join(lines) + "\n"


class MetricsView(View):
    def get(self, request):
        configured_token = settings.METRICS_TOKEN
        scheme, _, supplied_token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not configured_token or not hmac.compare_digest(configured_token.encode(), supplied_token.encode()):
            return HttpResponse(status=404)

        from monitoring.metrics import exposition
        payload, content_type = exposition()
        try:
            business = _business_metrics()
            database_up = 1
        except DatabaseError:
            # Keep HTTP counters available even when PostgreSQL is down.
            business = ""
            database_up = 0
        try:
            cache.set("monitoring:cache-probe", "ok", 60)
            cache_up = int(cache.get("monitoring:cache-probe") == "ok")
        except (redis.RedisError, ConnectionError, OSError, ValueError):
            cache_up = 0
        dependencies = (
            '# HELP glado_dependency_up Availability of application dependencies.\n'
            '# TYPE glado_dependency_up gauge\n'
            f'glado_dependency_up{{dependency="database"}} {database_up}\n'
            f'glado_dependency_up{{dependency="cache"}} {cache_up}\n'
        )
        response = HttpResponse(payload + (business + dependencies).encode(), content_type=content_type)
        response["Cache-Control"] = "no-store"
        return response
