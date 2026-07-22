import time

from . import wb_dom_parser


def page_dom_diagnostics(page):
    if not page:
        return {
            "dom_accessible": False,
            "dom_opened": False,
            "page_state": "browser_not_started",
        }

    try:
        snapshot = wb_dom_parser.dom_snapshot(page)
    except Exception:
        snapshot = {}
    url = str(snapshot.get("url") or getattr(page, "url", "") or "")[:2000]
    title = str(snapshot.get("title") or getattr(page, "title", "") or "")[:500]
    ready_state = str(snapshot.get("readyState") or "")[:30]
    user_agent = str(snapshot.get("userAgent") or getattr(page, "_glado_user_agent", "") or "")[:1000]
    html_length = int(snapshot.get("htmlLength") or 0)
    product_card_count = len(snapshot.get("cards") or [])
    body_preview = " ".join(str(snapshot.get("bodyText") or "")[:1200].split())
    state = wb_dom_parser.classify_dom_snapshot(snapshot)
    if state == "blocked":
        page_state = "wb_block_page"
    elif state == "cards_found":
        page_state = "product_cards_found"
    elif state == "loading":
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
        wb_dom_parser.close_browser(page)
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
