import time
from contextlib import suppress

from . import wb_dom_parser


PRODUCT_CARD_SELECTORS = (
    "xpath://article[contains(@class, 'product-card') and contains(@class, 'j-card-item')]",
    "xpath://article[contains(@class, 'product-card')]",
)
BLOCK_PAGE_MARKERS = (
    "подтвердите, что вы не робот",
    "подозрительная активность",
    "доступ ограничен",
    "слишком много запросов",
    "too many requests",
)


def _body_text(page, limit=1200):
    with suppress(Exception):
        body = page.ele("tag:body", timeout=2)
        if body:
            return str(body.text or "")[:limit]
    return ""


def page_dom_diagnostics(page):
    if not page:
        return {
            "dom_accessible": False,
            "dom_opened": False,
            "page_state": "browser_not_started",
        }

    url = ""
    title = ""
    ready_state = ""
    user_agent = ""
    html_length = 0
    product_card_count = 0
    with suppress(Exception):
        url = str(page.url or "")[:2000]
    with suppress(Exception):
        title = str(page.title or "")[:500]
    with suppress(Exception):
        ready_state = str(page.run_js("return document.readyState || ''") or "")[:30]
    with suppress(Exception):
        user_agent = str(page.run_js("return navigator.userAgent || ''") or "")[:1000]
    with suppress(Exception):
        html_length = int(page.run_js("return document.documentElement?.outerHTML?.length || 0") or 0)
    for selector in PRODUCT_CARD_SELECTORS:
        with suppress(Exception):
            product_card_count = max(product_card_count, len(page.eles(selector, timeout=0.2) or []))
        if product_card_count:
            break

    body_preview = " ".join(_body_text(page).split())
    lowered_body = body_preview.lower()
    if any(marker in lowered_body for marker in BLOCK_PAGE_MARKERS):
        page_state = "wb_block_page"
    elif product_card_count:
        page_state = "product_cards_found"
    elif "загружаем" in lowered_body:
        page_state = "wb_page_stuck_loading"
    elif ready_state or html_length or body_preview:
        page_state = "dom_open_no_cards"
    else:
        page_state = "product_cards_not_found"

    dom_accessible = bool(ready_state or html_length or body_preview)
    dom_opened = dom_accessible and page_state not in {"wb_block_page", "wb_page_stuck_loading"}
    return {
        "url": url,
        "title": title,
        "ready_state": ready_state,
        "html_length": html_length,
        "body_preview": body_preview,
        "product_card_count": product_card_count,
        "dom_accessible": dom_accessible,
        "dom_opened": dom_opened,
        "page_state": page_state,
        "user_agent": user_agent,
    }


def diagnose_wb_dom(*, seller_id, max_scrolls=2):
    """Inspect the restored parser without changing its browser or parsing behaviour."""

    seller_id = str(seller_id or "").strip()
    if not seller_id:
        raise wb_dom_parser.WBDOMParserError("seller_id is required for WB DOM diagnostics")

    started_at = time.monotonic()
    attempt_started_at = time.monotonic()
    page = None
    rows = {}
    error = None
    attempt = {
        "attempt": 1,
        "browser_started": False,
        "status": "failed",
    }
    try:
        page = wb_dom_parser.make_browser()
        attempt["browser_started"] = True
        rows = wb_dom_parser.parse_seller_page(
            page,
            seller_id,
            max_scrolls=max(0, min(int(max_scrolls), 5)),
        )
        attempt.update(page_dom_diagnostics(page))
        if attempt.get("page_state") in {"wb_block_page", "wb_page_stuck_loading"}:
            error = wb_dom_parser.WBDOMParserError(attempt["page_state"])
        else:
            attempt["status"] = "success"
    except Exception as exc:
        error = exc if isinstance(exc, wb_dom_parser.WBDOMParserError) else wb_dom_parser.WBDOMParserError(str(exc))
        attempt.update({"error_type": exc.__class__.__name__, "error": str(exc)[:2000]})
    finally:
        if not attempt.get("page_state"):
            attempt.update(page_dom_diagnostics(page))
        if page:
            with suppress(Exception):
                page.quit()
        attempt["duration_ms"] = round((time.monotonic() - attempt_started_at) * 1000)

    if error and not attempt.get("error"):
        attempt.update({"error_type": error.__class__.__name__, "error": str(error)[:2000]})
    serialized_rows = [rows[key] for key in sorted(rows)[:20]]
    return {
        "success": error is None,
        "parser_status": "success" if error is None else "failed",
        "error": str(error)[:2000] if error else "",
        "error_type": error.__class__.__name__ if error else "",
        "dom_opened": bool(attempt.get("dom_opened")),
        "fallback_recommended": error is not None,
        "requested": {"seller_id": seller_id},
        "rows_count": len(rows),
        "rows": serialized_rows,
        "attempts": [attempt],
        "duration_ms": round((time.monotonic() - started_at) * 1000),
    }
