"""Persist the next WB read, never a worker waiting for quota."""
import asyncio
import hashlib
import math
import uuid
from collections import defaultdict
from datetime import timedelta

import aiohttp
from django.db import transaction
from django.utils import timezone

from accounts.entitlements import plan_limit
from api_tokens.models import UserWBToken
from catalog.services import normalized_article_ids, source_article_count
from common.wb_api import inspect_wb_token_permissions
from common.wb_transport import simulator_url
from .daily_statistics import numeric
from .models import HistorySync, Statics
from . import tasks


class Deferred(Exception):
    def __init__(self, seconds):
        self.seconds = math.ceil(seconds)


def credential(token):
    return hashlib.sha256(token.wb_api_token.encode()).hexdigest()


def matches_connection(job, token):
    return job.credential == credential(token) and bool(job.report_id) == token.has_jem


def coverage(token):
    job = getattr(token, "history_sync", None)
    if not job or not matches_connection(job, token):
        return None
    return {"phase": job.phase, "requested": job.requested, "eligible": len(job.articles),
            "checked": job.checked, "returned": job.returned, "observed_days": job.observed_days,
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
    # Every daily refresh revisits recent days for delayed events.
    week = timezone.localdate() - timedelta(days=6)
    first = start.date() if token.has_jem else week
    with transaction.atomic():
        existing = HistorySync.objects.select_for_update().filter(token=token).first()
        if not (existing and existing.due and matches_connection(existing, token) and existing.articles == ids):
            HistorySync.objects.update_or_create(token=token, defaults={
                "credential": credential(token), "articles": ids, "start": first, "end": end.date(),
                "requested": max(source_article_count(token), len(articles)),
                "checked": 0, "returned": 0, "observed_days": 0, "incomplete": 0, "attempts": 0,
                "phase": "create" if token.has_jem else "history",
                "started": now, "due": now, "report_id": uuid.uuid4() if token.has_jem else None})
    return advance(token.pk)


async def request(job, token, batch):
    headers = {"Authorization": token.wb_api_token}
    ctx = tasks._wb_sync_request_failures.set([])
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            if job.phase == "history":
                return "rows", await tasks.get_sales_funnel_alternative_async(
                    batch, job.start.isoformat(), job.end.isoformat(), headers, session)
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
    for row in rows:
        day = timezone.datetime.fromisoformat(str(row["dt"])[:10]).date()
        nm = int(row.get("nmID") or row.get("nmId"))
        if nm not in batch or not job.start <= day <= job.end or (nm, day) in seen:
            raise ValueError("unexpected SKU/day")
        seen.add((nm, day))
        values = {key: numeric(row.get(key), money=key == "ordersSumRub")
                  for key in ("openCardCount", "addToCartCount", "ordersCount", "ordersSumRub")}
        fields = {"total_clicks": values["openCardCount"], "total_basket": values["addToCartCount"],
                  "openCardCount": values["openCardCount"], "addToCartCount": values["addToCartCount"],
                  "total_num_orders": values["ordersCount"], "total_sum_orders": values["ordersSumRub"]}
        if None in fields.values():
            job.incomplete += 1
        fields = {k: v for k, v in fields.items() if v is not None}
        if fields:
            groups[tuple(fields)].append(Statics(user_id=token.user_id, token=token, token_name=token.token_name,
                date=day, article_number_WB=str(nm), ad_spend_source="missing", **fields))
    for keys, objects in groups.items():
        Statics.objects.bulk_create(objects, update_conflicts=True, update_fields=list(keys),
            unique_fields=["user", "token", "date", "article_number_WB"], batch_size=500)
    job.observed_days += sum(map(len, groups.values()))
    job.returned += len({obj.article_number_WB for group in groups.values() for obj in group})
    job.checked += len(batch)
    from .views import invalidate_user_stats_cache
    transaction.on_commit(lambda: invalidate_user_stats_cache(token.user_id))


def advance(token_id):
    """Token mutex is shared with normal sync. Checkpoint and data commit together."""
    job = HistorySync.objects.filter(token_id=token_id, due__lte=timezone.now()).first()
    if not job:
        return "Not due"
    token = job.token
    batch = job.articles[job.checked:] if job.report_id else job.articles[job.checked:job.checked+20]
    delay = 3600 if job.report_id else 1800
    now = timezone.now()
    phase, rows = None, []
    try:
        if not permitted(token, job, batch):
            phase = "access"
        elif ((job.report_id and now-job.started >= timedelta(hours=48)) or
              (not job.report_id and job.end < timezone.localdate()-timedelta(days=6))):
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
        if current.started != job.started or current.checked != job.checked:
            return "Superseded"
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
                phase = "done" if job.checked == len(job.articles) else "history"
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
            tasks.mark_cabinet_sync_completed(token)
        job.save()
    return f"History {job.phase} {job.checked}/{len(job.articles)}"
