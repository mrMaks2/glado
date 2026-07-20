import logging

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.utils import timezone
from kombu.exceptions import OperationalError

from catalog.sync_health import calculate_sync_gap
from statistics_app.tasks import process_single_user_token

from .models import UserWBToken


logger = logging.getLogger("api_tokens.services")


class TokenSyncAlreadyRunning(Exception):
    pass


class TokenSyncNotRequired(Exception):
    pass


def token_sync_gap(token, *, now=None):
    try:
        cabinet = token.cabinet
    except ObjectDoesNotExist:
        cabinet = None
    last_synced_at = cabinet.last_synced_at if cabinet else None
    fallback_at = token.articles_synced_at or token.initial_sync_completed_at or token.created_at
    return calculate_sync_gap(last_synced_at, fallback_at=fallback_at, now=now)


def _prepare_token_sync(token, *, refresh_catalog):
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
    if refresh_catalog:
        try:
            from catalog.services import sync_token_catalog

            sync_token_catalog(token)
        except (DatabaseError, ObjectDoesNotExist):
            logger.exception("Could not sync normalized catalog for WB token %s", token.id)


def prepare_token_initial_sync(token):
    _prepare_token_sync(token, refresh_catalog=True)


def _enqueue_token_sync(token, interval, *, error_prefix, date_from=None, date_to=None):
    try:
        enqueue_options = {"args": [token.id, interval]}
        if date_from and date_to:
            enqueue_options["kwargs"] = {
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
            }
        task = process_single_user_token.apply_async(**enqueue_options)
    except OperationalError as exc:
        token.initial_sync_status = "failed"
        token.initial_sync_error = f"{error_prefix}: {exc}"
        token.initial_sync_completed_at = timezone.now()
        token.save(
            update_fields=[
                "initial_sync_status",
                "initial_sync_error",
                "initial_sync_completed_at",
                "updated_at",
            ]
        )
        logger.exception("Could not schedule data sync for WB token %s", token.id)
        return None

    token.initial_sync_task_id = task.id or ""
    token.save(update_fields=["initial_sync_task_id", "updated_at"])
    return task


def schedule_token_initial_sync(token):
    prepare_token_initial_sync(token)
    interval = 30 if token.has_jem else 7
    return _enqueue_token_sync(
        token,
        interval,
        error_prefix="Не удалось поставить первичную синхронизацию в очередь",
    )


def schedule_token_missing_sync(token_id, *, now=None):
    """Queue one exact backfill window and atomically block duplicate starts."""
    with transaction.atomic():
        token = (
            UserWBToken.objects.select_for_update()
            .get(pk=token_id, is_active=True, deleted_at__isnull=True)
        )
        if token.initial_sync_status in {"pending", "running"}:
            raise TokenSyncAlreadyRunning("Синхронизация этого кабинета уже выполняется.")

        gap = token_sync_gap(token, now=now)
        if not gap.is_stale or gap.missing_days < 1:
            raise TokenSyncNotRequired("Пропущенных данных для синхронизации нет.")
        _prepare_token_sync(token, refresh_catalog=False)

    task = _enqueue_token_sync(
        token,
        gap.missing_days,
        error_prefix="Не удалось поставить синхронизацию пропущенного периода в очередь",
        date_from=gap.date_from,
        date_to=gap.date_to,
    )
    return token, task, gap
