"""Best-effort redaction so nothing this CLI prints can ever be, or contain,
a bearer token / API key / other secret-shaped value.

This is defense in depth on top of never *constructing* output that embeds
a token in the first place (see ``commands/controls.py`` and
``commands/login.py``, neither of which ever formats the admin token into a
printed string). It exists so a future response field added on the server
side that happens to echo something secret-shaped can never leak through
the CLI's own printing path unnoticed.
"""
from __future__ import annotations

import re
from typing import Any

_REDACTED = "[REDACTED]"

# Field names whose values are always replaced outright, regardless of shape.
_SECRET_KEYS = {
    "admin_token",
    "token",
    "access_token",
    "bearer",
    "authorization",
    "code_verifier",
    "x-admin-token",
    "password",
    "secret",
}

# Bearer-token / purp admin session token shaped substrings inside otherwise
# harmless strings (e.g. an error message that echoed a header value).
_TOKEN_PATTERNS = [
    re.compile(r"purp_adm_[A-Za-z0-9_\-]+"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE),
]


def _scrub_string(value: str) -> str:
    for pattern in _TOKEN_PATTERNS:
        value = pattern.sub(_REDACTED, value)
    return value


def redact(value: Any) -> Any:
    """Recursively redact known-secret keys and token-shaped substrings."""
    if isinstance(value, dict):
        return {
            key: (_REDACTED if str(key).lower() in _SECRET_KEYS else redact(val))
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _scrub_string(value)
    return value
