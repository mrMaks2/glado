from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.conf import settings
from django.utils import timezone


@dataclass(frozen=True)
class SyncGap:
    last_synced_at: datetime
    elapsed_minutes: int
    elapsed_hours: int
    elapsed_label: str
    is_stale: bool
    missing_days: int
    date_from: date | None
    date_to: date | None


def calculate_sync_gap(last_synced_at, *, fallback_at=None, now=None):
    """Describe the exact time and WB date range missing after the last full sync."""
    now = now or timezone.now()
    last_update = last_synced_at or fallback_at or now
    if timezone.is_naive(last_update):
        last_update = timezone.make_aware(last_update, timezone.get_current_timezone())

    elapsed = max(now - last_update, timedelta(0))
    elapsed_minutes = max(int(elapsed.total_seconds() // 60), 0)
    elapsed_hours, remaining_minutes = divmod(elapsed_minutes, 60)
    elapsed_label = f"{elapsed_hours} ч"
    if remaining_minutes:
        elapsed_label += f" {remaining_minutes} мин"

    today = timezone.localdate(now)
    last_local_date = timezone.localtime(last_update).date()
    missing_days = max((today - last_local_date).days, 0)
    date_to = today - timedelta(days=1) if missing_days else None
    date_from = today - timedelta(days=missing_days) if missing_days else None

    return SyncGap(
        last_synced_at=last_update,
        elapsed_minutes=elapsed_minutes,
        elapsed_hours=elapsed_hours,
        elapsed_label=elapsed_label,
        is_stale=elapsed >= timedelta(hours=settings.CABINET_STALE_AFTER_HOURS),
        missing_days=missing_days,
        date_from=date_from,
        date_to=date_to,
    )


def format_sync_gap_message(gap):
    message = f"Успешной синхронизации не было {gap.elapsed_label}."
    if gap.missing_days and gap.date_from and gap.date_to:
        message += (
            f" Можно загрузить пропущенные данные WB за {gap.missing_days} дн.: "
            f"{gap.date_from:%d.%m.%Y}–{gap.date_to:%d.%m.%Y}."
        )
    return message
