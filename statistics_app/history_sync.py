"""Persist the next WB read, never a worker waiting for quota."""
import asyncio
import math
import uuid
from collections import defaultdict
from datetime import timedelta

import aiohttp
from django.db import transaction
from django.utils import timezone

from accounts.entitlements import plan_limit
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint
from catalog.services import normalized_article_ids, source_article_count
from common.wb_api import WB_FUNNEL_PRODUCTS_URL, inspect_wb_token_permissions
from common.wb_transport import simulator_url, wb_access
from .daily_statistics import numeric
from .models import HistorySync, Statics
from . import tasks


DAILY_BATCH = 1000
MAX_FUNNEL_DAYS = 365


class Deferred(Exception):
    def __init__(self, seconds):
        self.seconds = math.ceil(seconds)


def credential(token):
    return token_fingerprint(token.wb_api_token)


def matches_connection(job, token):
    return job.credential == credential(token) and bool(job.report_id) == token.has_jem


def coverage(token):
    job = getattr(token, "history_sync", None)
    if not job or not matches_connection(job, token):
        return None
    return {"phase": job.phase, "requested": job.requested, "eligible": len(job.articles),
            "batches_per_day": (len(job.articles)+DAILY_BATCH-1)//DAILY_BATCH,
            "pending_daily": job.pending_daily,
            "completed_days": max(0, (job.end-job.cursor_day).days) if job.cursor_day else 0,
            "checked": job.checked, "returned": job.returned + len(job.batch_returned),
            "next_day": (job.cursor_day or job.end) if job.phase == "history" else None,
            "observed_days": job.observed_days,
            "incomplete": job.incomplete, "expected_days": len(job.articles) * ((job.end-job.start).days+1),
            "start": job.start, "end": job.end, "next_at": job.due, "updated": job.updated}


def eligible(token, ids):
    limit = plan_limit(token.user, "products", token=token)
    return list(dict.fromkeys(int(n) for n in ids if str(n).isdigit() and int(n) > 0))[:limit]


def start_history(token, articles, interval, date_from, date_to):
    ids = eligible(token, articles)
    if not ids:
        tasks.mark_initial_sync_failed(token, "Нет доступных артикулов для истории")
        return "No eligible products"
    now = timezone.now()
    start, end = tasks.resolve_sync_period(interval, date_from=date_from, date_to=date_to)
    start, end = map(timezone.datetime.fromisoformat, (start, end))
    # A period aggregate represents a day only if the period is exactly one day.
    daily = not token.has_jem and interval == 1 and not date_from and not date_to
    first = start.date()
    if token.has_jem:
        phase = "create"
    elif daily:
        phase = "daily"
    else:
        phase = "history"
        history_limit = plan_limit(token.user, "history_days", token=token) or MAX_FUNNEL_DAYS
        first = max(first, timezone.localdate() - timedelta(days=min(MAX_FUNNEL_DAYS, history_limit)))
    with transaction.atomic():
        existing = HistorySync.objects.select_for_update().filter(token=token).first()
        same_catalog = existing and matches_connection(existing, token) and existing.articles == ids
        # A requested full history includes yesterday. It can replace an
        # unfinished daily snapshot, but the reverse would lose older dates.
        if same_catalog and existing.due and phase == existing.phase == "history":
            # Extend a repair without losing days already scheduled. A wider range
            # needs a fresh coverage count, while identical retries keep the cursor.
            first = min(first, existing.start)
        replace_daily = same_catalog and existing.phase == "daily" and phase == "history"
        wider = (same_catalog and phase == existing.phase == "history"
                 and (first < existing.start or end.date() > existing.end))
        if same_catalog and existing.due and not replace_daily and not wider:
            # Keep the original cursor intact. Queue dates missed during a long
            # initial import, including when the scheduler fires across midnight.
            if daily and existing.end < end.date():
                existing.pending_daily = max(existing.pending_daily or end.date(), end.date())
                existing.save(update_fields=["pending_daily"])
        elif (daily and same_catalog and existing.phase == "done" and existing.end == end.date()
              and existing.start == first and existing.observed_days == len(ids) and not existing.incomplete):
            return "Daily funnel already saved"
        else:
            HistorySync.objects.update_or_create(token=token, defaults={
                "credential": credential(token), "articles": ids, "start": first, "end": end.date(),
                "requested": max(source_article_count(token), len(articles)),
                "checked": 0, "returned": 0, "observed_days": 0, "incomplete": 0, "attempts": 0,
                "phase": phase, "pending_daily": (existing.pending_daily if existing and matches_connection(existing,token)
                    and existing.pending_daily and existing.pending_daily > end.date() else None), "cursor_day": None, "batch_returned": [],
                "started": now, "due": now, "report_id": uuid.uuid4() if token.has_jem else None})
    return advance(token.pk)


async def daily_rows(session, headers, batch, day, *, include_previous=True):
    """Read one day and optionally its immediate predecessor, never a multi-day total."""
    if not 1 <= len(batch) <= DAILY_BATCH or len(set(batch)) != len(batch):
        raise tasks.WBSyncConfigurationError("Некорректный размер пакета воронки WB")
    previous = (day - timedelta(days=1)).isoformat()
    selected_period = {"start": day.isoformat(), "end": day.isoformat()}
    past_period = {"start": previous, "end": previous}
    payload = {
        "selectedPeriod": selected_period,
        "nmIds": batch, "skipDeletedNm": True, "limit": len(batch), "offset": 0,
    }
    if include_previous:
        payload["pastPeriod"] = past_period
    result = await tasks.make_async_request(session, WB_FUNNEL_PRODUCTS_URL, headers, payload, "POST")
    tasks._raise_for_wb_sync_failures()
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict) or result.get("error") or not isinstance(data.get("products"), list):
        raise tasks.WBSyncConfigurationError("WB изменил формат дневной воронки")
    remaining = set(batch)
    rows = []
    for block in data["products"]:
        if not isinstance(block, dict):
            raise tasks.WBSyncConfigurationError("Некорректная карточка WB")
        product, statistic = block.get("product"), block.get("statistic")
        nm = product.get("nmId") if isinstance(product, dict) else None
        if type(nm) is not int or nm not in remaining or not isinstance(statistic, dict):
            raise tasks.WBSyncConfigurationError("Состав воронки WB не совпал с запросом")
        remaining.remove(nm)
        selected = statistic.get("selected")
        if not isinstance(selected, dict) or selected.get("period") != selected_period:
            raise tasks.WBSyncConfigurationError("WB вернул воронку за другой период")
        rows.append(tasks._funnel_row(nm, selected_period["start"], selected))
        past = statistic.get("past")
        if include_previous and isinstance(past, dict) and past.get("period") == past_period:
            rows.append(tasks._funnel_row(nm, previous, past))
    return rows


async def request(job, token, batch):
    headers = {"Authorization": token.wb_api_token}
    ctx = tasks._wb_sync_request_failures.set([])
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            if job.phase in ("daily", "history"):
                if not wb_access():
                    raise tasks.WBSyncAuthorizationError("Чтение WB отключено")
                day = job.cursor_day or job.end
                return "rows", await daily_rows(
                    session, headers, batch, day, include_previous=job.phase == "daily" or day > job.start)
            url = tasks.url_create_report
            report = str(job.report_id)
            if job.phase == "create":
                body = {"id": report, "reportType": "DETAIL_HISTORY_REPORT", "userReportName": "GlaDO",
                        "params": {"nmIDs": batch, "startDate": job.start.isoformat(),
                                   "endDate": job.end.isoformat(), "timezone": "Europe/Moscow",
                                   "aggregationLevel": "day", "skipDeletedNm": True}}
                result = await tasks.make_async_request(session, url, headers, body, "POST")
                tasks._raise_for_wb_sync_failures()
                if not isinstance(result, dict) or result.get("error"):
                    raise tasks.WBSyncRequestError()
                return "poll", []
            if job.phase == "poll":
                result = await tasks.make_async_request(session, url, headers,
                                                        params={"filter[downloadIds]": report})
                tasks._raise_for_wb_sync_failures()
                reports = result.get("data") if isinstance(result, dict) else None
                if not isinstance(reports, list):
                    raise tasks.WBSyncConfigurationError()
                status = next((r.get("status") for r in reports if r.get("id") == report), None)
                if status in ("FAILED", "FAIL", "ERROR", "EXPIRED"):
                    raise tasks.WBSyncConfigurationError()
                return ("download" if status == "SUCCESS" else "poll"), []
            content = await tasks.make_async_request(session, f"{url}/file/{report}", headers, expect_json=False)
            tasks._raise_for_wb_sync_failures()
            rows = await tasks.process_zip_report_async(content, session)
            if rows is None:
                raise tasks.WBSyncConfigurationError()
            return "rows", rows
    finally:
        tasks._wb_sync_request_failures.reset(ctx)


def permitted(token, job, batch):
    info = inspect_wb_token_permissions(token.wb_api_token)
    return (token.is_active and not token.deleted_at and token.user.is_active
            and matches_connection(job, token)
            and (info["is_basic"] or simulator_url()) and not info["expired"]
            and "Аналитика" in info["categories"]
            and set(batch).issubset(eligible(token, normalized_article_ids(token))))


def store_rows(job, token, batch, rows):
    """Update only fields actually observed. Preserve notes, ads, sales and previous values on gaps."""
    seen, groups = set(), defaultdict(list)
    allowed = set(batch)
    # Corrections share the same transaction, but do not inflate coverage of yesterday.
    previous = job.end - timedelta(days=1) if job.phase == "daily" else None
    next_day = None
    if job.phase == "history":
        selected_day = job.cursor_day or job.end
        next_day = selected_day - timedelta(days=1)
        # Only count the comparison day when WB supplied all four metrics for
        # every requested SKU. Otherwise fetch it explicitly on the next turn.
        comparison = [r for r in rows if r["dt"] == next_day.isoformat()]
        if len(comparison) == len(batch) and all(None not in row.values() for row in comparison):
            next_day -= timedelta(days=1)
        else:
            rows = [r for r in rows if r["dt"] == selected_day.isoformat()]
    observed, incomplete = set(), 0
    for row in rows:
        day = timezone.datetime.fromisoformat(str(row["dt"])[:10]).date()
        nm = int(row.get("nmID") or row.get("nmId"))
        if nm not in allowed or (day != previous and not job.start <= day <= job.end) or (nm, day) in seen:
            raise ValueError("unexpected SKU/day")
        seen.add((nm, day))
        values = {key: numeric(row.get(key), money=key == "ordersSumRub")
                  for key in ("openCardCount", "addToCartCount", "ordersCount", "ordersSumRub")}
        fields = {"total_clicks": values["openCardCount"], "total_basket": values["addToCartCount"],
                  "openCardCount": values["openCardCount"], "addToCartCount": values["addToCartCount"],
                  "total_num_orders": values["ordersCount"], "total_sum_orders": values["ordersSumRub"]}
        if day != previous and None in fields.values():
            incomplete += 1
        fields = {k: v for k, v in fields.items() if v is not None}
        if fields:
            if day != previous:
                observed.add((nm, day))
            groups[tuple(fields)].append(Statics(user_id=token.user_id, token=token, token_name=token.token_name,
                date=day, article_number_WB=str(nm), ad_spend_source="missing", **fields))
    for keys, objects in groups.items():
        Statics.objects.bulk_create(objects, update_conflicts=True, update_fields=list(keys),
            unique_fields=["user", "token", "date", "article_number_WB"], batch_size=500)
    job.observed_days += len(observed)
    job.incomplete += incomplete
    returned = set(job.batch_returned).union(nm for nm, day in observed)
    if next_day and next_day >= job.start:
        job.batch_returned = sorted(returned)
        job.cursor_day = next_day
    else:
        job.returned += len(returned)
        job.checked += len(batch)
        job.batch_returned = []
        job.cursor_day = None
    from .views import invalidate_user_stats_cache
    transaction.on_commit(lambda: invalidate_user_stats_cache(token.user_id))


def advance(token_id):
    """Token mutex is shared with normal sync. Checkpoint and data commit together."""
    job = HistorySync.objects.filter(token_id=token_id, due__lte=timezone.now()).first()
    if not job:
        return "Not due"
    token = job.token
    batch = job.articles[job.checked:] if job.report_id else job.articles[job.checked:job.checked+DAILY_BATCH]
    delay = 3600 if job.report_id else 1800
    now = timezone.now()
    phase, rows = None, []
    try:
        if not permitted(token, job, batch):
            phase = "access"
        elif ((job.report_id and now-job.started >= timedelta(hours=48)) or
              (not job.report_id and (job.cursor_day or job.end) < timezone.localdate()-timedelta(days=MAX_FUNNEL_DAYS))):
            phase = "expired"
        else:
            # In case the create response is lost, reconcile the same UUID before repeating anything.
            if job.phase == "create":
                HistorySync.objects.filter(pk=job.pk).update(phase="poll", due=now+timedelta(seconds=delay))
            phase, rows = asyncio.run(request(job, token, batch))
    except Deferred as exc:
        delay = exc.seconds
    except tasks.WBSyncAuthorizationError:
        phase = "access"
    except (tasks.WBSyncConfigurationError, ValueError, TypeError, KeyError):
        phase = "error"
    except (tasks.WBSyncRequestError, aiohttp.ClientError, TimeoutError):
        job.attempts += 1
        if job.phase == "create":
            job.phase = "poll"
        if job.attempts >= 5:
            phase = "error"

    with transaction.atomic():
        current = HistorySync.objects.select_for_update().get(pk=job.pk)
        if (current.started != job.started or current.checked != job.checked
                or current.cursor_day != job.cursor_day or current.updated != job.updated):
            return "Superseded"
        job.pending_daily = current.pending_daily
        token = UserWBToken.objects.select_for_update().get(pk=token_id)
        if not permitted(token, job, batch):
            phase = "access"
        if phase == "rows":
            try:
                store_rows(job, token, batch, rows)
            except (ValueError, KeyError, TypeError, OverflowError):
                phase = "error"
            else:
                job.attempts = 0
                phase = "done" if job.checked == len(job.articles) else job.phase
        job.phase = phase or job.phase
        job.due = timezone.now() + timedelta(seconds=delay)
        if phase in ("access", "error", "expired"):
            job.due = None
            tasks.mark_initial_sync_failed(token, {"access": "Проверьте подписку, токен и права на аналитику.",
                "error": "История WB не получена. Проверьте источник перед повтором.",
                "expired": "Окно WB истекло. Запустите обновление доступных дат."}[phase])
        elif phase == "done":
            job.due = None
            tasks.mark_initial_sync_completed(token, report_ready=job.returned > 0)
            if job.pending_daily and job.end < job.pending_daily:
                job.start = job.end = job.end + timedelta(days=1)
                job.checked = job.returned = job.observed_days = job.incomplete = 0
                job.phase = "daily"
                job.started = timezone.now()
                job.due = job.started + timedelta(seconds=delay)
            else:
                job.pending_daily = None
                tasks.mark_cabinet_sync_completed(token)
        job.save()
    return f"History {job.phase} {job.checked}/{len(job.articles)}"
