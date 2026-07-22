import logging
import os
import random
import re
import time
from contextlib import suppress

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


def get_user_agent():
    if UserAgent is None:
        return DEFAULT_USER_AGENT
    try:
        ua = UserAgent(browsers=["chrome", "edge"], os=["windows", "linux"], platforms="pc")
        return random.choice([ua.chrome, ua.edge])
    except Exception as exc:
        logger.info("fake_useragent fallback: %s", exc)
        return DEFAULT_USER_AGENT


def get_chromium_options():
    if ChromiumOptions is None:
        raise WBDOMParserError("DrissionPage is not installed")

    options = ChromiumOptions()
    browser_path = find_browser_path()
    if browser_path:
        options.set_browser_path(browser_path)

    profile_path = browser_profile_path()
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


def first_text(element, selectors):
    for selector in selectors:
        with suppress(Exception):
            found = element.ele(selector, timeout=2)
            text = found.text.strip() if found else ""
            if text:
                return text
    return ""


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
    user_agent = get_user_agent()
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
        page.set.user_agent(user_agent)
    setup_browser_properties(page)
    return page


def close_browser(page):
    if not page:
        return

    processes = _expand_process_tree(getattr(page, "_glado_browser_processes", {}))
    try:
        page.quit(timeout=_browser_exit_timeout(), force=True, del_data=False)
    except TypeError:
        with suppress(Exception):
            page.quit()
    except Exception as exc:
        logger.warning("Failed to close Chromium cleanly: %s", exc)
    finally:
        with suppress(Exception):
            _reap_browser_processes(processes)


def gradual_scroll(page, scroll_pixels=1800, pause=0.8, max_scrolls=12):
    last_height = None
    for _ in range(max_scrolls):
        with suppress(Exception):
            height = page.run_js("return document.documentElement.scrollHeight")
            if height == last_height:
                break
            last_height = height
        page.scroll.down(scroll_pixels)
        time.sleep(pause)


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


def parse_seller_page(page, seller_id, article_ids=None, max_scrolls=12):
    target_ids = {str(item) for item in (article_ids or []) if str(item).strip()}
    page.get(f"https://www.wildberries.ru/seller/{seller_id}")
    time.sleep(float(os.getenv("WB_DOM_INITIAL_WAIT", "5")))
    gradual_scroll(page, max_scrolls=max_scrolls)

    block_selectors = (
        "xpath://article[contains(@class, 'product-card') and contains(@class, 'j-card-item')]",
        "xpath://article[contains(@class, 'product-card')]",
    )
    blocks = []
    for selector in block_selectors:
        with suppress(Exception):
            page.wait.ele_displayed(selector, timeout=12)
            blocks = page.eles(selector, timeout=10)
            if blocks:
                break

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


def parse_detail_page(page, article):
    page.get(f"https://www.wildberries.ru/catalog/{article}/detail.aspx?targetUrl=MI")
    time.sleep(float(os.getenv("WB_DOM_DETAIL_WAIT", "4")))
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
    body_text = ""
    with suppress(Exception):
        body = page.ele("tag:body", timeout=4)
        body_text = body.text if body else ""
    price_data = parse_price_text(f"{price_text} {body_text[:2000]}")
    product_name = first_text(
        page,
        (
            "xpath://h1",
            "xpath://*[contains(@class, 'product-page__title')]",
            "xpath://*[contains(@class, 'productTitle')]",
        ),
    )
    return serialize_price(article, price_data, source="WB DOM detail", product_name=product_name)


def parse_wb_dom_prices(*, seller_id=None, article_ids=None, max_scrolls=12):
    if not seller_id and not article_ids:
        raise WBDOMParserError("seller_id or article_ids is required for WB DOM parsing")

    page = None
    rows = {}
    try:
        page = make_browser()
        if seller_id:
            rows.update(parse_seller_page(page, seller_id, article_ids=article_ids, max_scrolls=max_scrolls))

        missing_articles = []
        if article_ids:
            for article in article_ids:
                article_text = str(article).strip()
                if article_text and article_text not in rows:
                    missing_articles.append(article_text)

        for article in missing_articles[: int(os.getenv("WB_DOM_DETAIL_LIMIT", "120"))]:
            row = parse_detail_page(page, article)
            if row:
                rows[str(article)] = row

        return rows
    except Exception as exc:
        if isinstance(exc, WBDOMParserError):
            raise
        raise WBDOMParserError(str(exc)) from exc
    finally:
        close_browser(page)
