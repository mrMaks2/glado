"""Explicit transport seam: real WB by default, isolated simulator when enabled."""

import os
from urllib.parse import urlsplit, urlunsplit

from wb_simulator.tokens import decode_simulator_token

WB_HOSTS = frozenset({
    "common-api.wildberries.ru", "content-api.wildberries.ru",
    "discounts-prices-api.wildberries.ru", "advert-api.wildberries.ru",
    "statistics-api.wildberries.ru", "seller-analytics-api.wildberries.ru",
    "feedbacks-api.wildberries.ru", "card.wb.ru", "search.wb.ru",
    "www.wildberries.ru",
})


def simulator_url():
    base = os.getenv("WB_SIMULATOR_URL", "").rstrip("/")
    if not base:
        return ""
    parsed = urlsplit(base)
    allowed = os.getenv("WB_SIMULATOR_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,wb-simulator").split(",")
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in allowed
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"}):
        raise ValueError("Invalid or unapproved WB_SIMULATOR_URL")
    return base


def wb_transport_url(url, token_value=""):
    base = simulator_url()
    parsed = urlsplit(url)
    if base:
        if token_value:
            # Real credentials must never be sent to the test server.
            decode_simulator_token(token_value, check_expiry=False)
        if parsed.hostname not in WB_HOSTS:
            raise ValueError("Simulator mode refuses an unknown WB host")
        return f"{base}/wb/{parsed.hostname}" + urlunsplit(("", "", parsed.path, parsed.query, ""))
    if token_value and "glado-wb-simulator" in str(token_value):
        raise ValueError("Simulator credentials cannot be used against real WB")
    # The JWT issuer is encoded; detect it as well as the signature marker.
    if token_value:
        try:
            decode_simulator_token(token_value, check_expiry=False)
        except ValueError:
            pass
        else:
            raise ValueError("Simulator credentials cannot be used against real WB")
    return url


def wb_download_url(url):
    """In sandbox mode, even user-provided media must remain in the sandbox."""
    base = simulator_url()
    if not base:
        return url
    parsed, target = urlsplit(url), urlsplit(base)
    if (parsed.scheme, parsed.netloc) == (target.scheme, target.netloc) and not parsed.username:
        return url
    public = urlsplit(os.getenv("WB_SIMULATOR_PUBLIC_URL", ""))
    if public.hostname and (parsed.scheme, parsed.netloc) == (public.scheme, public.netloc) and not parsed.username:
        return base + urlunsplit(("", "", parsed.path, parsed.query, ""))
    if parsed.hostname in WB_HOSTS:
        return wb_transport_url(url)
    raise ValueError("External media downloads are disabled in WB simulator mode")
