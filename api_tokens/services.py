import logging

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError
from django.utils import timezone
from kombu.exceptions import OperationalError

from statistics_app.tasks import process_single_user_token


logger = logging.getLogger("api_tokens.services")


def prepare_token_initial_sync(token):
    token.initial_sync_status = "pending"
    token.initial_sync_task_id = ""
    token.initial_sync_error = ""
    token.initial_sync_started_at = None
    token.initial_sync_completed_at = None
    token.save(
        update_fields=[
            "initial_sync_status",
            "initial_sync_task_id",
            "initial_sync_error",
            "initial_sync_started_at",
            "initial_sync_completed_at",
            "updated_at",
        ]
    )
    try:
        from catalog.services import sync_token_catalog

        sync_token_catalog(token)
    except (DatabaseError, ObjectDoesNotExist):
        logger.exception("Could not sync normalized catalog for WB token %s", token.id)


def schedule_token_initial_sync(token):
    prepare_token_initial_sync(token)
    interval = 30 if token.has_jem else 7
    try:
        task = process_single_user_token.apply_async(args=[token.id, interval])
    except OperationalError as exc:
        token.initial_sync_status = "failed"
        token.initial_sync_error = f"Не удалось поставить первичную синхронизацию в очередь: {exc}"
        token.initial_sync_completed_at = timezone.now()
        token.save(
            update_fields=[
                "initial_sync_status",
                "initial_sync_error",
                "initial_sync_completed_at",
                "updated_at",
            ]
        )
        logger.exception("Could not schedule initial sync for WB token %s", token.id)
        return None

    token.initial_sync_task_id = task.id or ""
    token.save(update_fields=["initial_sync_task_id", "updated_at"])
    return task
