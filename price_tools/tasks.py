from celery import shared_task

from .services import (
    acquire_hourly_repricer_lock,
    hourly_reprice_active_tokens,
    process_enabled_repricer_rules,
    release_hourly_repricer_lock,
)


@shared_task
def run_hourly_repricer():
    lock_id = acquire_hourly_repricer_lock()
    if not lock_id:
        return {"skipped": "already_running"}

    try:
        price_refresh = hourly_reprice_active_tokens()
        rules = process_enabled_repricer_rules()
        return {"price_refresh": price_refresh, "repricer_rules": rules}
    finally:
        release_hourly_repricer_lock(lock_id)
