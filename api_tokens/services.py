import logging
from datetime import timedelta

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.utils import timezone
from kombu.exceptions import OperationalError

from catalog.sync_health import calculate_sync_gap
from statistics_app.tasks import process_single_user_token

from .models import UserWBToken


logger = logging.getLogger("api_tokens.services")
TOKEN_SYNC_STALE_AFTER = timedelta(minutes=30)


class TokenSyncAlreadyRunning(Exception):
    pass


class TokenSyncNotRequired(Exception):
    pass


def reconcile_stale_token_sync(token, *, now=None):
    """Turn an orphaned pending/running sync into a visible terminal state."""
    if token.initial_sync_status not in {"pending", "running"}:
        return False

    now = now or timezone.now()
    from statistics_app.models import HistorySync
    if HistorySync.objects.filter(token=token, credential=token.token_hash,
                                  due__gte=now - TOKEN_SYNC_STALE_AFTER).exists():
        return False
    started_at = token.initial_sync_started_at or token.updated_at or token.created_at
    if not started_at or now - started_at < TOKEN_SYNC_STALE_AFTER:
        return False

    message = (
        "Задача синхронизации не завершилась за 30 минут. "
        "Проверьте токен и запустите загрузку пропущенных данных повторно."
    )
    updated = UserWBToken.objects.filter(
        id=token.id,
        initial_sync_status__in={"pending", "running"},
    ).update(
        initial_sync_status="failed",
        initial_sync_error=message,
        initial_sync_completed_at=now,
    )
    if not updated:
        return False

    token.initial_sync_status = "failed"
    token.initial_sync_error = message
    token.initial_sync_completed_at = now
    logger.warning("Marked stale WB token sync %s as failed", token.id)
    return True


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
        reconcile_stale_token_sync(token, now=now)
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


def schedule_token_restore_sync(token_id, deleted_at, *, now=None):
    """Backfill only the full WB days missed while the token was disabled."""

    now = now or timezone.now()
    gap = calculate_sync_gap(deleted_at, now=now)
    if not gap.missing_days or not gap.date_from or not gap.date_to:
        token = UserWBToken.objects.get(pk=token_id, is_active=True, deleted_at__isnull=True)
        return token, None, gap

    with transaction.atomic():
        token = UserWBToken.objects.select_for_update().get(
            pk=token_id,
            is_active=True,
            deleted_at__isnull=True,
        )
        _prepare_token_sync(token, refresh_catalog=False)

    task = _enqueue_token_sync(
        token,
        gap.missing_days,
        error_prefix="Не удалось поставить восстановление пропущенных данных в очередь",
        date_from=gap.date_from,
        date_to=gap.date_to,
    )
    return token, task, gap
