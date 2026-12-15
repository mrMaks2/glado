import time

from . import wb_dom_parser


TRANSIENT_DOM_STATES = {
    "wb_dom_not_ready",
    "wb_page_stuck_loading",
    "browser_not_started",
}


def _dom_error_state(error):
    return str(getattr(error, "state", "") or error or "").strip().lower()


def _should_retry_dom(error):
    state = _dom_error_state(error)
    return state in TRANSIENT_DOM_STATES or any(marker in state for marker in TRANSIENT_DOM_STATES)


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


def diagnose_wb_dom(*, seller_id, max_scrolls=2, max_attempts=2, billing_actor=None):
    """Inspect the parser and retry transient page states in fresh browser sessions."""

    seller_id = str(seller_id or "").strip()
    if not seller_id:
        raise wb_dom_parser.WBDOMParserError("seller_id is required for WB DOM diagnostics")

    started_at = time.monotonic()
    rows = {}
    error = None
    attempts = []
    max_attempts = max(1, min(int(max_attempts or 1), 3))
    for attempt_number in range(1, max_attempts + 1):
        attempt_started_at = time.monotonic()
        page = None
        attempt_error = None
        attempt_rows = {}
        attempt = {
            "attempt": attempt_number,
            "browser_started": False,
            "status": "failed",
        }
        try:
            with wb_dom_parser.parser_allowance(None, actor=billing_actor) as measurement:
                page = wb_dom_parser.make_browser()
                attempt["browser_started"] = True
                attempt_rows = wb_dom_parser.parse_seller_page(
                    page,
                    seller_id,
                    max_scrolls=max(0, min(int(max_scrolls), 5)),
                )
                measurement["outcome"] = "success" if attempt_rows else "empty"
            attempt.update(page_dom_diagnostics(page))
            if attempt.get("page_state") in {"wb_block_page", "wb_page_stuck_loading"}:
                attempt_error = wb_dom_parser.WBDOMParserError(attempt["page_state"])
            else:
                attempt["status"] = "success"
        except Exception as exc:
            attempt_error = (
                exc
                if isinstance(exc, wb_dom_parser.WBDOMParserError)
                else wb_dom_parser.WBDOMParserError(str(exc))
            )
            attempt.update({"error_type": exc.__class__.__name__, "error": str(exc)[:2000]})
        finally:
            if not attempt.get("page_state"):
                attempt.update(page_dom_diagnostics(page))
            wb_dom_parser.close_browser(page)
            attempt["duration_ms"] = round((time.monotonic() - attempt_started_at) * 1000)

        if attempt_error and not attempt.get("error"):
            attempt.update(
                {
                    "error_type": attempt_error.__class__.__name__,
                    "error": str(attempt_error)[:2000],
                }
            )
        attempts.append(attempt)
        if attempt_error is None:
            rows = attempt_rows
            error = None
            break

        error = attempt_error
        if attempt_number >= max_attempts or not _should_retry_dom(attempt_error):
            break
        attempt["status"] = "retrying"

    last_attempt = attempts[-1] if attempts else {}
    serialized_rows = [rows[key] for key in sorted(rows)[:20]]
    return {
        "success": error is None,
        "parser_status": "success" if error is None else "failed",
        "error": str(error)[:2000] if error else "",
        "error_type": error.__class__.__name__ if error else "",
        "dom_opened": bool(last_attempt.get("dom_opened")),
        "fallback_recommended": error is not None,
        "requested": {"seller_id": seller_id},
        "rows_count": len(rows),
        "rows": serialized_rows,
        "attempts": attempts,
        "duration_ms": round((time.monotonic() - started_at) * 1000),
    }
