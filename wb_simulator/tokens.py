"""Synthetic JWT credentials. The public key below is ONLY for mock data."""

import base64
import hashlib
import hmac
import json
import time

SIGNING_KEY = b"glado-wb-simulator-public-test-key"


def _encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def issue_token(seller=9001, *, scopes=238, read_only=False, expires=None):
    payload = {"iss": "glado-wb-simulator", "seller": str(seller), "sid": str(seller),
               "s": scopes | ((1 << 30) if read_only else 0), "read_only": read_only,
               "exp": expires if expires is not None else 4102444800, "t": False}
    parts = [_encode(b'{"alg":"HS256","typ":"JWT"}'),
             _encode(json.dumps(payload, separators=(",", ":")).encode())]
    signed = ".".join(parts)
    return signed + "." + _encode(hmac.new(SIGNING_KEY, signed.encode(), hashlib.sha256).digest())


def decode_simulator_token(value, *, check_expiry=True):
    try:
        raw = str(value).removeprefix("Bearer ").strip()
        header, body, signature = raw.split(".")
        signed = f"{header}.{body}"
        expected = _encode(hmac.new(SIGNING_KEY, signed.encode(), hashlib.sha256).digest())
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if not isinstance(payload, dict) or not isinstance(payload.get("s"), int):
            raise ValueError
        if not hmac.compare_digest(expected, signature) or payload.get("iss") != "glado-wb-simulator":
            raise ValueError
        if check_expiry and payload["exp"] <= time.time():
            raise ValueError
        return payload
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ValueError("Only valid synthetic WB simulator credentials are accepted") from exc
