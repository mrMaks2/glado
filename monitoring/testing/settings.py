from glado_project.settings import *  # noqa: F403

# Only the harmless monitoring heartbeat is scheduled in the smoke database.
CELERY_BEAT_SCHEDULE = {
    "monitoring-smoke-heartbeat": {
        "task": "common.tasks.monitoring_heartbeat",
        "schedule": 5.0,
        "options": {"queue": "api", "expires": 20},
    },
}
