import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from contextlib import contextmanager

try:
    from DrissionPage import ChromiumOptions, ChromiumPage
except ImportError:
    ChromiumOptions = None
    ChromiumPage = None

try:
    from fake_useragent import UserAgent
except ImportError:
    UserAgent = None

try:
    import psutil
except ImportError:
    psutil = None


logger = logging.getLogger("wb_dom_parser")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

DEFAULT_SESSION_SIZE = 15
DEFAULT_MAX_TRANSITIONS_PER_MINUTE = 10
DEFAULT_PAGE_TIMEOUT = 6.0
DEFAULT_VERIFICATION_REFRESH_GRACE = 3.0
DEFAULT_SCROLL_PAUSE = 0.25

BLOCK_PAGE_MARKERS = (
    "подтвердите, что вы не робот",
    "подозрительная активность",
    "доступ ограничен",
    "слишком много запросов",
    "captcha-support@wb.ru",
    "too many requests",
)
EMPTY_PAGE_MARKERS = (
    "у продавца пока нет товаров",
    "товаров пока нет",
    "ничего не найдено",
    "ничего не нашлось",
)
LOADING_PAGE_MARKERS = (
    "загружаем товары",
    "идёт загрузка",
    "идет загрузка",
)

DOM_SNAPSHOT_SCRIPT = r"""
const selectors = [
    'article.product-card.j-card-item[data-nm-id]',
    'article.product-card[data-nm-id]',
    'article[data-nm-id]'
];
const nodes = [];
const seenNodes = new Set();
for (const selector of selectors) {
    for (const node of document.querySelectorAll(selector)) {
        if (!seenNodes.has(node)) {
            seenNodes.add(node);
            nodes.push(node);
        }
    }
}
const cards = nodes.map((card) => {
    const priceNode = card.querySelector(
        'ins.price__lower-price.wallet-price, ' +
        '[class*="wallet-price"], ' +
        '[class*="price__lower-price"], ' +
        '[class*="product-card__price"]'
    );
    const nameNode = card.querySelector('[class*="product-card__name"]');
    const priceBlock = priceNode?.closest('[class*="product-card__price"], [class*="price-wrap"], [class*="price-block"]');
    return {
        article: String(card.getAttribute('data-nm-id') || '').trim(),
        productName: String(nameNode?.textContent || '').trim(),
        priceText: String(priceNode?.textContent || '').trim(),
        priceBlockText: String(priceBlock?.innerText || priceBlock?.textContent || '').trim(),
        fullText: String(card.innerText || card.textContent || '').trim()
    };
});
return {
    readyState: String(document.readyState || ''),
    title: String(document.title || ''),
    url: String(location.href || ''),
    userAgent: String(navigator.userAgent || ''),
    htmlLength: Number(document.documentElement?.outerHTML?.length || 0),
    bodyText: String(document.body?.innerText || '').slice(0, 5000),
    height: Number(document.documentElement?.scrollHeight || 0),
    cards: cards
};
"""

DEFAULT_CHROME_PATHS = (
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/ms-playwright/chromium-1129/chrome-linux/chrome",
)

MONEY_RE = re.compile(r"(\d[\d\s]{0,12})\s*\u20bd")
DISCOUNT_RE = re.compile(r"[−-]\s*(\d{1,3})\s*%")


class WBDOMParserError(Exception):
    pass


class WBDOMPageStateError(WBDOMParserError):
    def __init__(self, state):
        self.state = str(state or "wb_dom_not_ready")
        super().__init__(self.state)


_USER_AGENT_LOCK = threading.Lock()
_LAST_SESSION_USER_AGENT = ""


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
    if os.name == "nt":
        return os.path.join(os.path.dirname(__file__), f"wb_browser_profile_{os.getpid()}")
    return f"/tmp/glado-wb-browser-profile-{os.getpid()}"


@lru_cache(maxsize=4)
def browser_major_version(browser_path=""):
    path = browser_path or find_browser_path()
    if not path:
        return 0
    try:
        completed = subprocess.run(
            [path, "--version"],
            capture_output=True,
            check=False,
            text=True,
            timeout=3,
        )
        match = re.search(r"\b(\d{2,3})\.\d+", f"{completed.stdout} {completed.stderr}")
        return int(match.group(1)) if match else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


def _compatible_user_agent(value, browser_major=0):
    user_agent = " ".join(str(value or "").split())
    if not user_agent:
        user_agent = DEFAULT_USER_AGENT
    if browser_major:
        version = f"{int(browser_major)}.0.0.0"
        user_agent = re.sub(r"Chrome/\d+(?:\.\d+){1,3}", f"Chrome/{version}", user_agent)
        user_agent = re.sub(r"Edg/\d+(?:\.\d+){1,3}", f"Edg/{version}", user_agent)
    return user_agent


def get_user_agent(browser_major=None):
    major = browser_major_version() if browser_major is None else int(browser_major or 0)
    if UserAgent is None:
        return _compatible_user_agent(DEFAULT_USER_AGENT, major)
    try:
        ua = UserAgent(
            browsers=["Chrome", "Edge"],
            os=["Windows"],
            platforms=["desktop"],
        )
        return _compatible_user_agent(ua.random, major)
    except Exception as exc:
        logger.info("fake_useragent fallback: %s", exc)
        return _compatible_user_agent(DEFAULT_USER_AGENT, major)


def get_session_user_agent(browser_major=None):
    global _LAST_SESSION_USER_AGENT

    major = browser_major_version() if browser_major is None else int(browser_major or 0)
    with _USER_AGENT_LOCK:
        candidate = ""
        for _ in range(8):
            candidate = get_user_agent(major)
            if candidate != _LAST_SESSION_USER_AGENT:
                break
        if candidate == _LAST_SESSION_USER_AGENT:
            edge_pattern = r"\s+Edg/\d+(?:\.\d+){1,3}"
            if re.search(edge_pattern, candidate):
                candidate = re.sub(edge_pattern, "", candidate)
            else:
                version = f"{major or 126}.0.0.0"
                candidate = f"{candidate} Edg/{version}"
        _LAST_SESSION_USER_AGENT = candidate
        return candidate


def get_chromium_options():
    if ChromiumOptions is None:
        raise WBDOMParserError("DrissionPage is not installed")

    options = ChromiumOptions()
    browser_path = find_browser_path()
    if browser_path:
        options.set_browser_path(browser_path)

    configured_profile = os.getenv("CHROME_USER_DATA_DIR") or os.getenv("WB_BROWSER_PROFILE_DIR")
    if configured_profile:
        os.makedirs(configured_profile, exist_ok=True)
        options.set_argument(f"--user-data-dir={configured_profile}")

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
        "Object.defineProperty(navigator, 'platform', {get: () => 'Win32'});",
        "window.chrome = window.chrome || {runtime: {}};",
    )
    for script in scripts:
        with suppress(Exception):
            page.run_js(script)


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


def _browser_exit_timeout():
    try:
        return max(0.1, float(os.getenv("WB_DOM_BROWSER_EXIT_TIMEOUT", "2")))
    except (TypeError, ValueError):
        return 2.0


def _child_process_snapshot():
    if psutil is None:
        return {}
    try:
        return {process.pid: process.create_time() for process in psutil.Process().children(recursive=True)}
    except psutil.Error:
        return {}


def _expand_process_tree(processes):
    if psutil is None:
        return dict(processes or {})

    expanded = dict(processes or {})
    for pid, created_at in tuple(expanded.items()):
        try:
            process = psutil.Process(pid)
            if process.create_time() != created_at:
                continue
            for child in process.children(recursive=True):
                expanded[child.pid] = child.create_time()
        except psutil.Error:
            continue
    return expanded


def _matching_processes(processes):
    if psutil is None:
        return []

    matches = []
    for pid, created_at in (processes or {}).items():
        try:
            process = psutil.Process(pid)
            if process.create_time() == created_at:
                matches.append(process)
        except psutil.Error:
            continue
    return matches


def _reap_browser_processes(processes):
    tracked = _matching_processes(processes)
    if not tracked:
        return

    _, alive = psutil.wait_procs(tracked, timeout=0.2)
    for process in alive:
        with suppress(psutil.Error):
            process.terminate()
    _, alive = psutil.wait_procs(alive, timeout=_browser_exit_timeout())
    for process in alive:
        with suppress(psutil.Error):
            process.kill()
    if alive:
        psutil.wait_procs(alive, timeout=_browser_exit_timeout())


def make_browser():
    if ChromiumPage is None:
        raise WBDOMParserError("DrissionPage is not installed")
    options = get_chromium_options()
    user_agent = get_session_user_agent(browser_major_version(find_browser_path()))
    options.set_argument(f"--user-agent={user_agent}")
    processes_before = _child_process_snapshot()
    try:
        page = ChromiumPage(addr_or_opts=options)
    except Exception:
        processes_after = _child_process_snapshot()
        with suppress(Exception):
            _reap_browser_processes(
                {
                    pid: created_at
                    for pid, created_at in processes_after.items()
                    if processes_before.get(pid) != created_at
                }
            )
        raise
    processes_after = _child_process_snapshot()
    with suppress(Exception):
        page._glado_browser_processes = {
            pid: created_at for pid, created_at in processes_after.items() if processes_before.get(pid) != created_at
        }
    with suppress(Exception):
        page._glado_delete_browser_data = not bool(
            os.getenv("CHROME_USER_DATA_DIR") or os.getenv("WB_BROWSER_PROFILE_DIR")
        )
        page._glado_user_agent = user_agent
        page._glado_browser_profile_path = str(page.browser.user_data_path or "")
    with suppress(Exception):
        page.set.user_agent(user_agent)
    setup_browser_properties(page)
    return page


def close_browser(page):
    if not page:
        return

    processes = _expand_process_tree(getattr(page, "_glado_browser_processes", {}))
    delete_browser_data = bool(getattr(page, "_glado_delete_browser_data", True))
    raw_profile_path = getattr(page, "_glado_browser_profile_path", "")
    profile_path = os.fspath(raw_profile_path) if isinstance(raw_profile_path, (str, Path)) else ""
    try:
        page.quit(
            timeout=_browser_exit_timeout(),
            force=True,
            del_data=delete_browser_data,
        )
    except TypeError:
        with suppress(Exception):
            page.quit()
    except Exception as exc:
        logger.warning("Failed to close Chromium cleanly: %s", exc)
    finally:
        with suppress(Exception):
            _reap_browser_processes(processes)
        if delete_browser_data:
            _remove_temporary_profile(profile_path)


def _remove_temporary_profile(profile_path):
    if not profile_path:
        return
    try:
        path = Path(profile_path).resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        relative = path.relative_to(temp_root)
    except (OSError, ValueError):
        logger.warning("Refusing to remove browser profile outside the temporary directory: %s", profile_path)
        return

    lowered_parts = {part.lower() for part in relative.parts}
    safe_profile = (
        {"drissionpage", "autoportdata"}.issubset(lowered_parts)
        or path.name.lower().startswith("glado-wb-browser-profile-")
    )
    if not safe_profile:
        logger.warning("Refusing to remove an unrecognized browser profile: %s", path)
        return

    for _ in range(3):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.05)
    logger.warning("Could not remove temporary browser profile: %s", path)


def cleanup_stale_temporary_profiles():
    if os.getenv("CHROME_USER_DATA_DIR") or os.getenv("WB_BROWSER_PROFILE_DIR"):
        return
    root = Path(tempfile.gettempdir(), "DrissionPage", "autoPortData")
    if not root.is_dir():
        return

    active_profiles = set()
    if psutil is not None:
        for process in psutil.process_iter(["cmdline"]):
            try:
                for argument in process.info.get("cmdline") or []:
                    if argument.startswith("--user-data-dir="):
                        active_profiles.add(Path(argument.split("=", 1)[1]).resolve())
            except (psutil.Error, OSError):
                continue

    for profile in root.iterdir():
        try:
            resolved = profile.resolve()
        except OSError:
            continue
        if profile.is_dir() and resolved not in active_profiles:
            _remove_temporary_profile(resolved)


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


def dom_snapshot(page):
    snapshot = page.run_js(DOM_SNAPSHOT_SCRIPT, timeout=1.5)
    return snapshot if isinstance(snapshot, dict) else {}


def classify_dom_snapshot(snapshot):
    cards = snapshot.get("cards") or []
    body_text = str(snapshot.get("bodyText") or "").lower()
    if any(marker in body_text for marker in BLOCK_PAGE_MARKERS):
        return "blocked"
    if cards:
        return "cards_found"
    if any(marker in body_text for marker in EMPTY_PAGE_MARKERS):
        return "empty"
    if any(marker in body_text for marker in LOADING_PAGE_MARKERS):
        return "loading"
    return "pending"


def wait_for_seller_dom(page, deadline):
    started_at = time.monotonic()
    wait_window = max(0.0, deadline - started_at)
    verification_grace = max(
        0.0,
        min(
            _float_env("WB_DOM_VERIFICATION_REFRESH_GRACE", DEFAULT_VERIFICATION_REFRESH_GRACE),
            DEFAULT_VERIFICATION_REFRESH_GRACE,
        ),
    )
    hard_deadline = deadline + verification_grace
    verification_refresh_handled = False
    snapshot = {}
    state = "pending"
    while True:
        try:
            snapshot = dom_snapshot(page)
            state = classify_dom_snapshot(snapshot)
        except Exception as exc:
            # WB briefly opens its browser-verification page and then replaces the
            # document. DrissionPage reports that expected reload as ContextLostError.
            # Give the replacement document the original wait window, bounded by a
            # small grace period; ordinary slow/empty pages keep the six-second limit.
            if exc.__class__.__name__ == "ContextLostError" and not verification_refresh_handled:
                deadline = min(hard_deadline, time.monotonic() + wait_window)
                verification_refresh_handled = True
        if state in {"cards_found", "empty", "blocked"}:
            return snapshot, state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return snapshot, state
        time.sleep(min(0.2, remaining))


def gradual_scroll(page, snapshot, *, target_ids=None, scroll_pixels=1800, pause=None, max_scrolls=12):
    pause = max(0.2, min(_float_env("WB_DOM_SCROLL_PAUSE", DEFAULT_SCROLL_PAUSE) if pause is None else pause, 0.3))
    current = snapshot or {}
    current_count = len(current.get("cards") or [])
    target_ids = set(target_ids or [])
    for _ in range(max(0, int(max_scrolls))):
        if target_ids:
            found_ids = {
                str(card.get("article") or "").strip()
                for card in current.get("cards") or []
                if isinstance(card, dict)
            }
            if target_ids.issubset(found_ids):
                break
        page.scroll.down(scroll_pixels)
        time.sleep(pause)
        try:
            updated = dom_snapshot(page)
        except Exception:
            break
        state = classify_dom_snapshot(updated)
        if state == "blocked":
            raise WBDOMPageStateError("wb_block_page")
        updated_count = len(updated.get("cards") or [])
        current = updated
        if updated_count <= current_count:
            break
        current_count = updated_count
    return current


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


def rows_from_snapshot(snapshot, article_ids=None):
    target_ids = {str(item).strip() for item in (article_ids or []) if str(item).strip()}
    rows = {}
    for card in snapshot.get("cards") or []:
        if not isinstance(card, dict):
            continue
        article = str(card.get("article") or "").strip()
        if not article or (target_ids and article not in target_ids):
            continue
        # Product names often end with numeric model/SKU IDs. MONEY_RE allows
        # whitespace inside amounts, so combining a title and price across a
        # newline can turn "Model 101\n900 ₽" into 101900. Prefer the price
        # container and strip the exact title from legacy snapshots.
        product_name = str(card.get("productName") or "").strip()
        full_text = str(card.get("fullText") or "")
        if product_name:
            full_text = full_text.replace(product_name, "", 1)
        price_data = parse_price_text(f"{card.get('priceText', '')} {card.get('priceBlockText') or full_text}")
        row = serialize_price(
            article,
            price_data,
            source="WB DOM seller",
            product_name=str(card.get("productName") or "").strip(),
        )
        if row:
            rows[article] = row
    return rows


def parse_seller_page(page, seller_id, article_ids=None, max_scrolls=12):
    from common.wb_transport import wb_transport_url
    target_ids = {str(item).strip() for item in (article_ids or []) if str(item).strip()}
    page_timeout = max(1.0, min(_float_env("WB_DOM_PAGE_TIMEOUT", DEFAULT_PAGE_TIMEOUT), 6.0))
    page.get(
        wb_transport_url(f"https://www.wildberries.ru/seller/{seller_id}"),
        retry=0,
        timeout=page_timeout,
    )
    deadline = time.monotonic() + page_timeout
    snapshot, state = wait_for_seller_dom(page, deadline)
    if state == "blocked":
        raise WBDOMPageStateError("wb_block_page")
    if state == "empty":
        return {}
    if state != "cards_found":
        reason = "wb_page_stuck_loading" if state == "loading" else "wb_dom_not_ready"
        raise WBDOMPageStateError(reason)

    snapshot = gradual_scroll(
        page,
        snapshot,
        target_ids=target_ids,
        max_scrolls=max_scrolls,
    )
    return rows_from_snapshot(snapshot, article_ids=target_ids)


@contextmanager
def parser_allowance(token, *, actor=None):
    """Meter product work; raw diagnostic calls remain an operator-only tool."""
    if token is None and actor is None:
        yield {}
        return
    from django.conf import settings
    from common.wb_transport import simulator_url
    if not getattr(settings, "PARSER_BILLING_CAP_VERIFIED", False) and not simulator_url():
        raise WBDOMParserError("Публичные проверки приостановлены до проверки оплачиваемого трафика и предела провайдера")
    import uuid
    from accounts.usage import ResourceLimitExceeded, reserve_parser_run, reserve_operator_parser_run, finish_parser_run
    try:
        reservation, fresh = reserve_operator_parser_run(actor, uuid.uuid4().hex) if actor else reserve_parser_run(token, uuid.uuid4().hex)
    except ResourceLimitExceeded as exc:
        raise WBDOMParserError(str(exc)) from exc
    if not fresh:
        raise WBDOMParserError("Проверка уже зарегистрирована")
    started = time.monotonic()
    measurement = {"outcome": "error"}
    try:
        yield measurement
        if measurement["outcome"] == "error":
            measurement["outcome"] = "completed"
    except Exception as exc:
        state = str(getattr(exc, "state", ""))
        measurement["outcome"] = "blocked" if state == "wb_block_page" else ("timeout" if "timeout" in str(exc).lower() else "unrecognized_or_error")
        raise
    finally:
        finish_parser_run(reservation.pk, outcome=measurement["outcome"], elapsed_ms=(time.monotonic()-started)*1000)


def parse_wb_dom_prices(*, seller_id=None, article_ids=None, max_scrolls=12, billing_token=None):
    if not seller_id:
        raise WBDOMParserError("seller_id is required for WB DOM parsing")

    page = None
    rows = {}
    try:
        with parser_allowance(billing_token) as measurement:
            page = make_browser()
            rows.update(parse_seller_page(page, seller_id, article_ids=article_ids, max_scrolls=max_scrolls))
            measurement["outcome"] = "success" if rows else "empty"

        return rows
    except Exception as exc:
        if isinstance(exc, WBDOMParserError):
            raise
        raise WBDOMParserError(str(exc)) from exc
    finally:
        close_browser(page)
        cleanup_stale_temporary_profiles()


class NavigationRateLimiter:
    def __init__(self, max_per_minute=DEFAULT_MAX_TRANSITIONS_PER_MINUTE):
        max_per_minute = max(1, int(max_per_minute))
        self.interval = 60.0 / max_per_minute
        self.next_transition_at = 0.0

    def wait(self):
        now = time.monotonic()
        delay = self.next_transition_at - now
        if delay > 0:
            time.sleep(delay)
            now = time.monotonic()
        self.next_transition_at = max(now, self.next_transition_at) + self.interval


def parse_wb_dom_prices_batch(
    seller_ids,
    *,
    max_scrolls=12,
    session_size=None,
    max_transitions_per_minute=None,
    billing_tokens=None,
):
    """Parse cabinets sequentially while reusing Chromium and deferring blocked pages."""

    normalized_ids = [str(item or "").strip() for item in seller_ids]
    normalized_ids = [item for item in normalized_ids if item]
    session_size = max(
        10,
        min(
            int(session_size or _int_env("WB_DOM_SESSION_SIZE", DEFAULT_SESSION_SIZE)),
            20,
        ),
    )
    transitions_per_minute = max(
        1,
        min(
            int(
                max_transitions_per_minute
                or _int_env("WB_DOM_MAX_TRANSITIONS_PER_MINUTE", DEFAULT_MAX_TRANSITIONS_PER_MINUTE)
            ),
            DEFAULT_MAX_TRANSITIONS_PER_MINUTE,
        ),
    )
    limiter = NavigationRateLimiter(transitions_per_minute)
    results = []
    deferred = []
    page = None
    session_uses = 0
    session_number = 0

    try:
        total = len(normalized_ids)
        for index, seller_id in enumerate(normalized_ids, start=1):
            started_at = time.monotonic()
            entry = {
                "seller_id": seller_id,
                "session": session_number,
                "user_agent": str(getattr(page, "_glado_user_agent", "")),
            }
            try:
                with parser_allowance((billing_tokens or {}).get(seller_id)) as measurement:
                    if page is None or session_uses >= session_size:
                        if page is not None:
                            close_browser(page)
                        page = make_browser()
                        session_uses = 0
                        session_number += 1
                    entry["session"] = session_number
                    entry["user_agent"] = str(getattr(page, "_glado_user_agent", ""))
                    limiter.wait()
                    rows = parse_seller_page(page, seller_id, max_scrolls=max_scrolls)
                    measurement["outcome"] = "success" if rows else "empty"
                entry.update(
                    {
                        "status": "success" if rows else "empty",
                        "rows": rows,
                        "rows_count": len(rows),
                    }
                )
            except WBDOMPageStateError as exc:
                entry.update(
                    {
                        "status": "deferred",
                        "state": exc.state,
                        "error": str(exc),
                        "rows": {},
                        "rows_count": 0,
                    }
                )
                deferred.append(seller_id)
                if exc.state == "wb_block_page":
                    close_browser(page)
                    page = None
                    session_uses = 0
            except Exception as exc:
                entry.update(
                    {
                        "status": "error",
                        "error": str(exc),
                        "rows": {},
                        "rows_count": 0,
                    }
                )
                close_browser(page)
                page = None
                session_uses = 0
            finally:
                entry["duration_seconds"] = round(time.monotonic() - started_at, 3)
                results.append(entry)
                logger.info(
                    "WB DOM batch progress %s/%s: seller=%s status=%s rows=%s duration=%.3fs session=%s",
                    index,
                    total,
                    seller_id,
                    entry.get("status"),
                    entry.get("rows_count", 0),
                    entry["duration_seconds"],
                    entry.get("session"),
                )
                if page is not None:
                    session_uses += 1
    finally:
        if page is not None:
            close_browser(page)
        cleanup_stale_temporary_profiles()

    return {
        "processed": len(results),
        "sessions": session_number,
        "deferred_seller_ids": deferred,
        "results": results,
    }
