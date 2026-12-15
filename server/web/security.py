"""Token handling and canonical hashing, independent of persistence and HTTP."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets

SESSION_COOKIE = "getdata_session"
SESSION_SECONDS = 12 * 60 * 60
ACCOUNT_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,63}$"
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def valid_token(token: str | None) -> bool:
    return token is not None and _TOKEN_PATTERN.fullmatch(token) is not None


def token_digest(token: str) -> str:
    return hashlib.sha256(f"session:{token}".encode("ascii")).hexdigest()


def csrf_token(token: str) -> str:
    # The CSRF token cannot be used as a session bearer or derived from the stored digest.
    return hashlib.sha256(f"csrf:{token}".encode("ascii")).hexdigest()


def csrf_matches(token: str, supplied: str | None) -> bool:
    return (supplied is not None and len(supplied) == 64 and supplied.isascii()
            and hmac.compare_digest(csrf_token(token), supplied))


def content_digest(data: object) -> str:
    canonical = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()
