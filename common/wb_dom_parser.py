import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import suppress
from functools import lru_cache

try:
    import psutil
except ImportError:
    psutil = None

try:
    from DrissionPage import ChromiumOptions, ChromiumPage
except ImportError:
    ChromiumOptions = None
    ChromiumPage = None

try:
    from fake_useragent import UserAgent
except ImportError:
    UserAgent = None

logger = logging.getLogger("wb_dom_parser")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

DEFAULT_CHROME_PATHS = (
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/ms-playwright/chromium-1129/chrome-linux/chrome",
)
_last_user_agent = ""
_dom_blocked_until = 0.0

PRODUCT_CARD_SELECTORS = (
    "xpath://article[contains(@class, 'product-card') and contains(@class, 'j-card-item')]",
    "xpath://article[contains(@class, 'product-card')]",
    "xpath://article[@data-nm-id]",
    "xpath://li[@data-nm-id]",
)
BLOCK_PAGE_MARKERS = (
    "подтвердите, что вы не робот",
    "подозрительная активность",
    "доступ ограничен",
    "слишком много запросов",
    "too many requests",
)
EMPTY_PAGE_MARKERS = (
    "ничего не нашлось",
    "у продавца пока нет товаров",
    "товары не найдены",
)

MONEY_RE = re.compile(r"(\d[\d\s]{0,12})\s*\u20bd")
DISCOUNT_RE = re.compile(r"[−-]\s*(\d{1,3})\s*%")
CHROMIUM_VERSION_RE = re.compile(r"\b(?:Chromium|Chrome)\s+(\d+(?:\.\d+){1,3})")
USER_AGENT_VERSION_RE = re.compile(r"\b(Chrome|Edg)/(\d+(?:\.\d+){0,3})")
BLOCK_RETRY_AFTER_RE = re.compile(r"новая\s+попытка\s+через\s+(\d{1,3}):(\d{2})", re.IGNORECASE)


class WBDOMParserError(Exception):
    pass


class WBDOMPageNotReady(WBDOMParserError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class WBDOMDeadlineExceeded(WBDOMParserError):
    pass


def _float_env(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return int(default)


def _parse_deadline():
    return time.monotonic() + max(1.0, _float_env("WB_DOM_PARSE_BUDGET", "180"))


def _ensure_deadline(deadline, stage):
    if deadline is not None and time.monotonic() >= deadline:
        raise WBDOMDeadlineExceeded(f"wb_dom_deadline_exceeded:{stage}")


def _deadline_sleep(seconds, deadline, stage):
    _ensure_deadline(deadline, stage)
    delay = max(0.0, float(seconds))
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WBDOMDeadlineExceeded(f"wb_dom_deadline_exceeded:{stage}")
        delay = min(delay, remaining)
    if delay:
        time.sleep(delay)
    _ensure_deadline(deadline, stage)


def find_browser_path():
    configured = os.getenv("CHROME_PATH") or os.getenv("CHROMIUM_PATH")
    if configured:
        return configured
    for path in DEFAULT_CHROME_PATHS:
        if os.path.exists(path):
            return path
    return ""


def browser_profile_path():
    configured = os.getenv("CHROME_USER_DATA_DIR") or os.getenv("WB_BROWSER_PROFILE_DIR")
    if configured:
        return configured
    return os.path.join(tempfile.gettempdir(), "glado-wb-browser-profile")


@lru_cache(maxsize=1)
def chromium_version():
    browser_path = find_browser_path()
    if not browser_path:
        return ""
    try:
        completed = subprocess.run(
            [browser_path, "--version"],
            capture_output=True,
            check=False,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    match = CHROMIUM_VERSION_RE.search(f"{completed.stdout} {completed.stderr}")
    return match.group(1) if match else ""


def compatible_user_agent(value):
    candidate = str(value or "").strip()
    if "Chrome/" not in candidate:
        candidate = DEFAULT_USER_AGENT

    version = chromium_version()
    if not version:
        return candidate
    reduced_version = f"{version.split('.', 1)[0]}.0.0.0"
    return USER_AGENT_VERSION_RE.sub(lambda match: f"{match.group(1)}/{reduced_version}", candidate)


def get_user_agent():
    global _last_user_agent

    if UserAgent is None:
        return compatible_user_agent(DEFAULT_USER_AGENT)
    try:
        ua = UserAgent(
            browsers=["Chrome", "Edge"],
            os=["Windows", "Linux"],
            platforms=["desktop"],
        )
        candidates = list(
            dict.fromkeys(
                compatible_user_agent(value)
                for value in (ua.chrome, ua.edge, ua.random, DEFAULT_USER_AGENT)
                if value
            )
        )
        rotating_candidates = [value for value in candidates if value and value != _last_user_agent]
        selected = random.choice(rotating_candidates or candidates)
        _last_user_agent = selected
        return selected
    except Exception as exc:
        logger.info("fake_useragent fallback: %s", exc)
        return compatible_user_agent(DEFAULT_USER_AGENT)


def get_chromium_options():
    if ChromiumOptions is None:
        raise WBDOMParserError("DrissionPage is not installed")

    options = ChromiumOptions()
    options.set_load_mode("eager")
    options.set_timeouts(
        base=max(1.0, _float_env("WB_DOM_BASE_TIMEOUT", "5")),
        page_load=max(5.0, _float_env("WB_DOM_PAGE_LOAD_TIMEOUT", "30")),
        script=max(1.0, _float_env("WB_DOM_SCRIPT_TIMEOUT", "10")),
    )
    browser_path = find_browser_path()
    if browser_path:
        options.set_browser_path(browser_path)

    profile_path = browser_profile_path()
    if profile_path:
        os.makedirs(profile_path, exist_ok=True)
        options.set_argument(f"--user-data-dir={profile_path}")

    for argument in (
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-blink-features=AutomationControlled",
        "--disable-extensions",
        "--disable-software-rasterizer",
        "--disable-setuid-sandbox",
        "--window-size=1920,1080",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-sync",
        "--no-first-run",
        "--disable-default-apps",
        "--disable-component-update",
        "--disk-cache-size=16777216",
        "--media-cache-size=8388608",
        "--password-store=basic",
        "--use-mock-keychain",
        "--lang=ru-RU,ru;q=0.9,en;q=0.8",
        "--accept-lang=ru-RU,ru;q=0.9,en;q=0.8",
    ):
        options.set_argument(argument)

    if hasattr(options, "auto_port"):
        options.auto_port()
    else:
        options.set_argument("--remote-debugging-port=0")

    return options


def setup_browser_properties(page):
    scripts = (
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});",
        "Object.defineProperty(navigator, 'languages', {get: () => ['ru-RU', 'ru', 'en-US', 'en']});",
        "window.chrome = window.chrome || {runtime: {}};",
    )
    for script in scripts:
        with suppress(Exception):
            page.run_js(script)


def setup_browser_identity(page, user_agent):
    version_match = USER_AGENT_VERSION_RE.search(user_agent)
    reduced_version = version_match.group(2) if version_match else "126.0.0.0"
    major_version = reduced_version.split(".", 1)[0]
    full_version = chromium_version() or reduced_version
    is_edge = "Edg/" in user_agent
    is_windows = "Windows" in user_agent
    browser_brand = "Microsoft Edge" if is_edge else "Google Chrome"
    platform = "Windows" if is_windows else "Linux"
    navigator_platform = "Win32" if is_windows else "Linux x86_64"
    brands = [
        {"brand": "Not_A Brand", "version": "99"},
        {"brand": "Chromium", "version": major_version},
        {"brand": browser_brand, "version": major_version},
    ]
    full_version_list = [
        {"brand": "Not_A Brand", "version": "99.0.0.0"},
        {"brand": "Chromium", "version": full_version},
        {"brand": browser_brand, "version": full_version},
    ]
    try:
        page.run_cdp(
            "Emulation.setUserAgentOverride",
            userAgent=user_agent,
            acceptLanguage="ru-RU,ru;q=0.9,en;q=0.8",
            platform=navigator_platform,
            userAgentMetadata={
                "brands": brands,
                "fullVersionList": full_version_list,
                "platform": platform,
                "platformVersion": "10.0.0" if is_windows else "6.0.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            },
        )
    except Exception:
        logger.info("Could not set complete Chromium User-Agent metadata", exc_info=True)
        with suppress(Exception):
            page.set.user_agent(user_agent, platform=navigator_platform)


def money_to_int(value):
    digits = re.sub(r"\D", "", str(value or ""))
    return int(digits) if digits else None


def extract_money_values(text):
    values = []
    for match in MONEY_RE.findall(text or ""):
        value = money_to_int(match)
        if value:
            values.append(value)
    return values


def extract_discount(text):
    match = DISCOUNT_RE.search(text or "")
    if not match:
        return 0
    return int(match.group(1))


def parse_price_text(text):
    values = extract_money_values(text)
    if not values:
        return None
    display_price = values[0]
    old_price = max(values) if len(values) > 1 else display_price
    return {
        "display_price": display_price,
        "old_price": old_price,
        "discount": extract_discount(text),
        "price_text": " ".join(str(text or "").split()),
    }


def first_text(element, selectors):
    for selector in selectors:
        with suppress(Exception):
            found = element.ele(selector, timeout=2)
            text = found.text.strip() if found else ""
            if text:
                return text
    return ""


def _direct_child_pids():
    if psutil is None:
        return set()
    try:
        return {process.pid for process in psutil.Process(os.getpid()).children(recursive=False)}
    except (psutil.Error, OSError):
        return set()


def _browser_profile_from_page(page):
    with suppress(Exception):
        options = page.browser._chromium_options
        return str(options.user_data_path or "")
    return ""


def _remove_ephemeral_profile(profile_path):
    if not profile_path or browser_profile_path():
        return
    try:
        temp_root = os.path.realpath(tempfile.gettempdir())
        resolved = os.path.realpath(profile_path)
        is_child = os.path.commonpath((temp_root, resolved)) == temp_root and resolved != temp_root
        if is_child and "DrissionPage" in resolved.split(os.sep):
            shutil.rmtree(resolved, ignore_errors=True)
    except (OSError, ValueError):
        logger.warning("Could not remove the temporary WB browser profile", exc_info=True)


def _reap_browser_processes(process_ids):
    if psutil is not None and process_ids:
        processes = []
        for process_id in process_ids:
            with suppress(psutil.Error):
                processes.append(psutil.Process(process_id))

        _, alive = psutil.wait_procs(
            processes,
            timeout=max(0.1, _float_env("WB_DOM_BROWSER_EXIT_TIMEOUT", "2")),
        )
        for process in alive:
            with suppress(psutil.Error):
                for child in process.children(recursive=True):
                    with suppress(psutil.Error):
                        child.kill()
                process.kill()
        if alive:
            psutil.wait_procs(alive, timeout=2)

    if os.name != "nt":
        while True:
            try:
                process_id, _ = os.waitpid(-1, os.WNOHANG)
            except (ChildProcessError, OSError):
                break
            if process_id == 0:
                break


def make_browser():
    if ChromiumPage is None:
        raise WBDOMParserError("DrissionPage is not installed")
    options = get_chromium_options()
    user_agent = get_user_agent()
    options.set_argument(f"--user-agent={user_agent}")
    child_pids_before = _direct_child_pids()
    try:
        page = ChromiumPage(addr_or_opts=options)
    except Exception:
        _reap_browser_processes(_direct_child_pids() - child_pids_before)
        raise
    with suppress(Exception):
        page._glado_browser_process_ids = _direct_child_pids() - child_pids_before
    with suppress(Exception):
        page._glado_user_agent = user_agent
    setup_browser_identity(page, user_agent)
    setup_browser_properties(page)
    return page


def close_browser(page):
    if not page:
        return
    process_ids = set(getattr(page, "_glado_browser_process_ids", set()) or set())
    profile_path = _browser_profile_from_page(page)
    try:
        page.quit(
            timeout=max(0.1, _float_env("WB_DOM_BROWSER_QUIT_TIMEOUT", "1")),
            force=True,
            del_data=not bool(browser_profile_path()),
        )
    except TypeError:
        with suppress(Exception):
            page.quit()
    except Exception:
        logger.warning("WB DOM browser did not quit cleanly", exc_info=True)
    finally:
        _reap_browser_processes(process_ids)
        _remove_ephemeral_profile(profile_path)


def gradual_scroll(page, scroll_pixels=1800, pause=0.8, max_scrolls=12, *, on_step=None, deadline=None):
    last_height = None
    for _ in range(max_scrolls):
        _ensure_deadline(deadline, "seller_scroll")
        with suppress(Exception):
            height = page.run_js("return document.documentElement.scrollHeight")
            if height == last_height:
                break
            last_height = height
        page.scroll.down(scroll_pixels)
        _deadline_sleep(pause, deadline, "seller_scroll_pause")
        if on_step is not None and on_step() is False:
            break


def serialize_price(article, price_data, *, source, product_name=""):
    if not price_data:
        return None
    return {
        "article": str(article),
        "product_name": product_name or "",
        "price": price_data["old_price"],
        "discount": price_data["discount"],
        "discounted_price": price_data["display_price"],
        "status": source,
        "source": source,
        "price_text": price_data["price_text"],
    }


def page_body_text(page, limit=4000):
    with suppress(Exception):
        body = page.ele("tag:body", timeout=2)
        if body:
            return str(body.text or "")[:limit]
    return ""


def classify_unready_page(page):
    body = page_body_text(page).lower()
    if any(marker in body for marker in BLOCK_PAGE_MARKERS):
        return "wb_block_page"
    if "загружаем" in body:
        return "wb_page_stuck_loading"
    if any(marker in body for marker in EMPTY_PAGE_MARKERS):
        return "empty_seller"
    return "product_cards_not_found"


def retry_after_seconds(value):
    match = BLOCK_RETRY_AFTER_RE.search(str(value or ""))
    if not match:
        return 0
    return int(match.group(1)) * 60 + int(match.group(2))


def page_retry_after_seconds(page):
    return retry_after_seconds(page_body_text(page))


def page_dom_diagnostics(page):
    """Return a bounded, JSON-safe snapshot of the currently opened WB page."""

    if not page:
        return {
            "dom_accessible": False,
            "dom_opened": False,
            "page_state": "browser_not_started",
        }

    url = ""
    title = ""
    ready_state = ""
    html_length = 0
    product_card_count = 0

    with suppress(Exception):
        url = str(page.url or "")[:2000]
    with suppress(Exception):
        title = str(page.title or "")[:500]
    with suppress(Exception):
        ready_state = str(page.run_js("return document.readyState || ''") or "")[:30]
    with suppress(Exception):
        html_length = int(page.run_js("return document.documentElement?.outerHTML?.length || 0") or 0)
    for selector in PRODUCT_CARD_SELECTORS:
        with suppress(Exception):
            product_card_count = max(product_card_count, len(page.eles(selector, timeout=0.2) or []))
        if product_card_count:
            break

    body_preview = " ".join(page_body_text(page, limit=1200).split())
    classified_state = classify_unready_page(page)
    if product_card_count:
        page_state = "product_cards_found"
    elif classified_state == "product_cards_not_found" and (ready_state or html_length or body_preview):
        page_state = "dom_open_no_cards"
    else:
        page_state = classified_state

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
        "user_agent": str(getattr(page, "_glado_user_agent", "") or "")[:1000],
        "browser_process_count": len(set(getattr(page, "_glado_browser_process_ids", set()) or set())),
    }


def find_product_blocks(page, timeout=None, *, deadline=None):
    timeout = _float_env("WB_DOM_CARD_WAIT", "12") if timeout is None else max(0.0, float(timeout))
    if deadline is not None:
        timeout = min(timeout, max(0.0, deadline - time.monotonic()))
    wait_deadline = time.monotonic() + timeout

    while True:
        for selector in PRODUCT_CARD_SELECTORS:
            with suppress(Exception):
                blocks = page.eles(selector, timeout=0.25)
                if blocks:
                    return blocks
        if time.monotonic() >= wait_deadline:
            return []
        _deadline_sleep(min(0.35, wait_deadline - time.monotonic()), deadline, "seller_card_wait")


def collect_product_rows(blocks, *, target_ids=None):
    target_ids = target_ids or set()
    rows = {}
    for block in blocks or []:
        article = ""
        with suppress(Exception):
            article = str(block.attr("data-nm-id") or "").strip()
        if not article or (target_ids and article not in target_ids):
            continue

        price_text = first_text(
            block,
            (
                "xpath:.//ins[contains(@class, 'price__lower-price') and contains(@class, 'wallet-price')]",
                "xpath:.//*[contains(@class, 'wallet-price')]",
                "xpath:.//*[contains(@class, 'price__lower-price')]",
                "xpath:.//*[contains(@class, 'product-card__price')]",
            ),
        )
        full_text = ""
        with suppress(Exception):
            full_text = block.text
        price_data = parse_price_text(f"{price_text} {full_text}")
        product_name = first_text(block, ("xpath:.//*[contains(@class, 'product-card__name')]",))
        row = serialize_price(article, price_data, source="WB DOM seller", product_name=product_name)
        if row:
            rows[article] = row
    return rows


def navigate(page, url, *, deadline=None):
    _ensure_deadline(deadline, "before_navigation")
    page.get(url)
    _ensure_deadline(deadline, "page_navigation")


def parse_seller_page(page, seller_id, article_ids=None, max_scrolls=12, *, deadline=None):
    target_ids = {str(item).strip() for item in (article_ids or []) if str(item).strip()}
    navigate(page, f"https://www.wildberries.ru/seller/{seller_id}", deadline=deadline)
    _deadline_sleep(_float_env("WB_DOM_INITIAL_WAIT", "5"), deadline, "seller_initial_wait")

    blocks = find_product_blocks(page, deadline=deadline)
    if not blocks:
        reason = classify_unready_page(page)
        if reason == "empty_seller":
            return {}
        raise WBDOMPageNotReady(reason)

    had_product_blocks = bool(blocks)
    rows = collect_product_rows(blocks, target_ids=target_ids)
    del blocks

    def collect_visible_cards():
        visible_blocks = find_product_blocks(page, timeout=1.5, deadline=deadline)
        rows.update(collect_product_rows(visible_blocks, target_ids=target_ids))
        return not target_ids or not target_ids.issubset(rows)

    if not target_ids or not target_ids.issubset(rows):
        gradual_scroll(
            page,
            max_scrolls=max_scrolls,
            on_step=collect_visible_cards,
            deadline=deadline,
        )

    if had_product_blocks and not rows and not target_ids:
        raise WBDOMPageNotReady("product_prices_not_found")
    return rows


def parse_detail_page(page, article, *, deadline=None):
    navigate(
        page,
        f"https://www.wildberries.ru/catalog/{article}/detail.aspx?targetUrl=MI",
        deadline=deadline,
    )
    _deadline_sleep(_float_env("WB_DOM_DETAIL_WAIT", "4"), deadline, "detail_initial_wait")
    price_text = first_text(
        page,
        (
            "xpath://*[contains(@class, 'priceBlockWalletPrice')]",
            "xpath://*[contains(@class, 'priceBlockPriceGroup')]",
            "xpath://*[contains(@class, 'priceBlockFinalPrice')]",
            "xpath://ins[contains(@class, 'price__lower-price') and contains(@class, 'wallet-price')]",
            "xpath://*[contains(@class, 'wallet-price')]",
        ),
    )
    body_text = page_body_text(page, limit=2000)
    price_data = parse_price_text(f"{price_text} {body_text[:2000]}")
    if not price_data:
        reason = classify_unready_page(page)
        if reason in {"wb_block_page", "wb_page_stuck_loading"}:
            raise WBDOMPageNotReady(reason)
        return None
    product_name = first_text(
        page,
        (
            "xpath://h1",
            "xpath://*[contains(@class, 'product-page__title')]",
            "xpath://*[contains(@class, 'productTitle')]",
        ),
    )
    return serialize_price(article, price_data, source="WB DOM detail", product_name=product_name)


def _parse_wb_dom_prices_once(page, *, seller_id=None, article_ids=None, max_scrolls=12, deadline=None):
    rows = {}
    normalized_articles = list(
        dict.fromkeys(str(article).strip() for article in (article_ids or []) if str(article).strip())
    )
    detail_first_limit = max(0, _int_env("WB_DOM_DETAIL_FIRST_LIMIT", "3"))
    detail_first = bool(normalized_articles) and len(normalized_articles) <= detail_first_limit
    detail_error = None

    if detail_first:
        for article in normalized_articles:
            _ensure_deadline(deadline, "before_detail")
            try:
                row = parse_detail_page(page, article, deadline=deadline)
            except WBDOMPageNotReady as exc:
                detail_error = exc
                break
            if row:
                rows[article] = row
        if set(normalized_articles).issubset(rows):
            return rows
        if not seller_id:
            if detail_error:
                raise detail_error
            return rows

    seller_error = None
    if seller_id:
        try:
            rows.update(
                parse_seller_page(
                    page,
                    seller_id,
                    article_ids=normalized_articles,
                    max_scrolls=max_scrolls,
                    deadline=deadline,
                )
            )
        except WBDOMPageNotReady as exc:
            if not normalized_articles:
                raise
            seller_error = exc

    missing_articles = []
    if normalized_articles and not detail_first:
        missing_articles = [article for article in normalized_articles if article not in rows]

    for article in missing_articles[: max(0, _int_env("WB_DOM_DETAIL_LIMIT", "120"))]:
        _ensure_deadline(deadline, "before_detail")
        row = parse_detail_page(page, article, deadline=deadline)
        if row:
            rows[article] = row
    if not rows and (detail_error or seller_error):
        raise detail_error or seller_error
    return rows


def _retry_backoff(attempt):
    base = max(0.0, _float_env("WB_DOM_RETRY_BACKOFF", "2"))
    jitter = max(0.0, _float_env("WB_DOM_RETRY_JITTER", "0.5"))
    return base * (2**attempt) + random.uniform(0, jitter)


def diagnose_wb_dom(*, seller_id=None, article_ids=None, max_scrolls=2, max_retries=None):
    """Run the real parser and return a bounded per-session diagnostic report."""

    seller_id = str(seller_id or "").strip()
    normalized_articles = list(
        dict.fromkeys(str(article).strip() for article in (article_ids or []) if str(article).strip())
    )
    if not seller_id and not normalized_articles:
        raise WBDOMParserError("seller_id or article_ids is required for WB DOM diagnostics")

    retry_count = _int_env("WB_DOM_MAX_RETRIES", "1") if max_retries is None else int(max_retries)
    retry_count = max(0, min(retry_count, 2))
    deadline = _parse_deadline()
    started_at = time.monotonic()
    attempts = []
    rows = {}
    last_error = None

    for attempt_index in range(retry_count + 1):
        page = None
        attempt_started_at = time.monotonic()
        attempt_report = {
            "attempt": attempt_index + 1,
            "browser_started": False,
            "status": "failed",
        }
        try:
            page = make_browser()
            attempt_report["browser_started"] = True
            rows = _parse_wb_dom_prices_once(
                page,
                seller_id=seller_id or None,
                article_ids=normalized_articles,
                max_scrolls=max(0, min(int(max_scrolls), 5)),
                deadline=deadline,
            )
            attempt_report["status"] = "success"
            last_error = None
        except WBDOMParserError as exc:
            last_error = exc
            attempt_report.update({"error_type": exc.__class__.__name__, "error": str(exc)[:2000]})
        except Exception as exc:
            last_error = WBDOMParserError(str(exc))
            attempt_report.update({"error_type": exc.__class__.__name__, "error": str(exc)[:2000]})
        finally:
            attempt_report.update(page_dom_diagnostics(page))
            attempt_report["retry_after_seconds"] = retry_after_seconds(attempt_report.get("body_preview"))
            close_browser(page)
            attempt_report["duration_ms"] = round((time.monotonic() - attempt_started_at) * 1000)
            attempts.append(attempt_report)

        if last_error is None or isinstance(last_error, WBDOMDeadlineExceeded):
            break
        if isinstance(last_error, WBDOMPageNotReady) and last_error.reason == "wb_block_page":
            break
        if attempt_index < retry_count:
            try:
                retry_after = attempts[-1].get("retry_after_seconds", 0)
                delay = max(_retry_backoff(attempt_index), retry_after + 1 if retry_after else 0)
                _deadline_sleep(delay, deadline, "diagnostic_retry_backoff")
            except WBDOMDeadlineExceeded as exc:
                last_error = exc
                break

    serialized_rows = [rows[key] for key in sorted(rows)[:20]]
    return {
        "success": last_error is None,
        "parser_status": "success" if last_error is None else "failed",
        "error": str(last_error)[:2000] if last_error else "",
        "error_type": last_error.__class__.__name__ if last_error else "",
        "dom_opened": any(item.get("dom_opened") for item in attempts),
        "fallback_recommended": last_error is not None,
        "requested": {
            "seller_id": seller_id,
            "article_ids": normalized_articles,
        },
        "rows_count": len(rows),
        "rows": serialized_rows,
        "attempts": attempts,
        "duration_ms": round((time.monotonic() - started_at) * 1000),
    }


def parse_wb_dom_prices(*, seller_id=None, article_ids=None, max_scrolls=12, max_retries=None):
    global _dom_blocked_until

    if not seller_id and not article_ids:
        raise WBDOMParserError("seller_id or article_ids is required for WB DOM parsing")
    if time.monotonic() < _dom_blocked_until:
        raise WBDOMPageNotReady("wb_block_page")

    retry_count = _int_env("WB_DOM_MAX_RETRIES", "1") if max_retries is None else int(max_retries)
    retry_count = max(0, retry_count)
    deadline = _parse_deadline()
    last_error = None

    for attempt in range(retry_count + 1):
        page = None
        retry_after = 0
        try:
            page = make_browser()
            return _parse_wb_dom_prices_once(
                page,
                seller_id=seller_id,
                article_ids=article_ids,
                max_scrolls=max_scrolls,
                deadline=deadline,
            )
        except WBDOMParserError as exc:
            last_error = exc
            if isinstance(exc, WBDOMPageNotReady) and exc.reason == "wb_block_page":
                retry_after = page_retry_after_seconds(page)
        except Exception as exc:
            last_error = WBDOMParserError(str(exc))
        finally:
            close_browser(page)

        if isinstance(last_error, WBDOMDeadlineExceeded):
            break
        if isinstance(last_error, WBDOMPageNotReady) and last_error.reason == "wb_block_page":
            cooldown = max(
                retry_after + 1 if retry_after else 0,
                _float_env("WB_DOM_BLOCK_COOLDOWN", "60"),
            )
            _dom_blocked_until = max(_dom_blocked_until, time.monotonic() + cooldown)
            break
        if attempt < retry_count:
            delay = max(_retry_backoff(attempt), retry_after + 1 if retry_after else 0)
            logger.warning(
                "WB DOM parsing failed (%s), retrying in a new browser session after %.1fs",
                last_error,
                delay,
            )
            _deadline_sleep(delay, deadline, "retry_backoff")

    raise last_error or WBDOMParserError("WB DOM parser failed")
