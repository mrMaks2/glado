"""Service integration for the original WB browser parser.

Reserve before browser startup. The parser resolves its final destination through
wb_transport_url(), so a browser that fails to start consumes no navigation.
"""
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar

from . import wb_dom_parser as parser
from .wb_dom_parser import WBDOMParserError
from .wb_transport import manual_storefront_enabled, seller_page_url


_active_checks = ContextVar("active_public_checks", default=None)


def claim_storefront(url):
    """Mark the outgoing navigation and return whether the demo uses public WB."""
    seller_id = url.rsplit("/", 1)[-1]
    check = (_active_checks.get() or {}).get(seller_id)
    if not check or check["source"] != "storefront" or check["started"]:
        raise WBDOMParserError("Нет разрешения на загрузку витрины")
    try:
        canonical = seller_page_url(seller_id)
    except ValueError as exc:
        raise WBDOMParserError(str(exc)) from exc
    direct = check.get("public_url")
    if url != canonical or (direct and (not manual_storefront_enabled() or direct != canonical)):
        raise WBDOMParserError("Недопустимый адрес витрины WB")
    check["started"] = True
    return bool(direct)


@contextmanager
def parser_allowance(token, *, actor=None, source="storefront", seller_id=None):
    """Reserve before startup. A Celery redelivery reuses the same attempt keys."""
    import uuid
    from celery import current_task
    from accounts.usage import ResourceLimitExceeded, reserve_parser_run, reserve_operator_parser_run, finish_parser_run
    if token is None and actor is None:
        raise WBDOMParserError("Укажите кабинет или оператора проверки")
    request = current_task.request if current_task else None
    if request and request.id:
        request.public_attempt = getattr(request, "public_attempt", 0) + 1
        key = f"{request.id}:{source}:{request.public_attempt}"
    else:
        key = uuid.uuid4().hex
    try:
        if actor is not None:
            reservation, fresh = reserve_operator_parser_run(actor, key, source=source)
        else:
            reservation, fresh = reserve_parser_run(token, key, source=source)
    except ResourceLimitExceeded as exc:
        raise WBDOMParserError(str(exc)) from exc
    if not fresh:
        raise WBDOMParserError("Проверка уже зарегистрирована")
    started = time.monotonic()
    measurement = {"outcome": "error", "started": False, "source": source}
    # Each active reservation authorizes just one navigation for its seller.
    # An ExitStack holds separate reservations when the parser reuses a browser.
    context = _active_checks.set({**(_active_checks.get() or {}), str(seller_id): measurement})
    try:
        yield measurement
        if measurement["outcome"] == "error":
            measurement["outcome"] = "completed"
    except Exception as exc:
        state = str(getattr(exc, "state", ""))
        if state == "wb_block_page" or measurement["outcome"] == "blocked":
            from accounts.usage import stop_public_source
            stop_public_source(source)
        measurement["outcome"] = "blocked" if state == "wb_block_page" or measurement["outcome"] == "blocked" else ("timeout" if "timeout" in str(exc).lower() else "unrecognized_or_error")
        raise
    finally:
        _active_checks.reset(context)
        release = not measurement["started"]
        finish_parser_run(reservation.pk, outcome="not_started" if release else measurement["outcome"],
                          release=release, elapsed_ms=(time.monotonic()-started)*1000)


def parse_wb_dom_prices(*, seller_id=None, article_ids=None, max_scrolls=12, billing_token=None):
    with parser_allowance(billing_token, seller_id=seller_id) as measurement:
        rows = parser.parse_wb_dom_prices(seller_id=seller_id, article_ids=article_ids, max_scrolls=max_scrolls)
        measurement["outcome"] = "success" if rows else "empty"
        return rows


def parse_wb_dom_prices_batch(seller_ids, *, billing_tokens=None, **options):
    """Keep the original browser sessions and deferred results, with per-seller billing."""
    sellers = list(dict.fromkeys(str(item).strip() for item in seller_ids if str(item or "").strip()))
    checks = {}
    results = {}
    with ExitStack() as stack:
        for seller_id in sellers:
            token = (billing_tokens or {}).get(seller_id)
            try:
                checks[seller_id] = stack.enter_context(parser_allowance(token, seller_id=seller_id))
            except WBDOMParserError as exc:
                results[seller_id] = {"seller_id": seller_id, "status": "error", "error": str(exc),
                                      "rows": {}, "rows_count": 0}
        report = parser.parse_wb_dom_prices_batch(list(checks), **options) if checks else {
            "sessions": 0, "deferred_seller_ids": [], "results": [],
        }
        for item in report["results"]:
            seller_id = item["seller_id"]
            results[seller_id] = item
            if item.get("state") == "wb_block_page":
                from accounts.usage import stop_public_source
                stop_public_source("storefront")
                checks[seller_id]["outcome"] = "blocked"
            else:
                checks[seller_id]["outcome"] = item["status"]
    return {**report, "processed": len(results), "results": [results[key] for key in sellers]}
