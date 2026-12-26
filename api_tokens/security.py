"""Helpers for handling WB credentials without exposing their values."""

import hashlib
import hmac

from django.conf import settings


def normalize_token_value(value):
    normalized = str(value or "").strip()
    if normalized.lower().startswith("bearer "):
        normalized = normalized[7:].strip()
    return normalized


def token_fingerprint(value):
    """Return a non-reversible, keyed fingerprint for equality checks.

    The WB credential itself must remain encrypted because the server has to
    send it to WB. This fingerprint is used for duplicate detection and never
    replaces the encrypted operational value.
    """

    key = getattr(settings, "TOKEN_FINGERPRINT_KEY", None) or getattr(settings, "SECRET_KEY", None)
    if not key:
        raise RuntimeError("TOKEN_FINGERPRINT_KEY or SECRET_KEY must be configured")
    return hmac.new(
        str(key).encode("utf-8"),
        normalize_token_value(value).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def ensure_operational_token_value(value):
    """Return a raw credential only while its saved token is operational."""

    record = value if hasattr(value, "wb_api_token") else None
    raw_value = getattr(value, "wb_api_token", value)
    if record is not None and (getattr(record, "deleted_at", None) or not getattr(record, "is_active", True)):
        raise ValueError("WB API токен отключён и не может использоваться до восстановления.")

    normalized = normalize_token_value(raw_value)
    if not normalized:
        return normalized

    # Keep the check keyed and non-reversible. An active replacement with the
    # same WB credential is allowed because WB cannot distinguish that value.
    from .models import UserWBToken

    fingerprint = token_fingerprint(normalized)
    disabled = UserWBToken.objects.filter(token_hash=fingerprint, deleted_at__isnull=False).exists()
    active = UserWBToken.objects.filter(
        token_hash=fingerprint,
        deleted_at__isnull=True,
        is_active=True,
    ).exists()
    if disabled and not active:
        raise ValueError("WB API токен отключён и не может использоваться до восстановления.")
    return normalized
