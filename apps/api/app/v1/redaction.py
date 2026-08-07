"""Secret redaction and size bounds for externally visible runtime data."""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from itertools import islice
from typing import Any


_REDACTED = "[REDACTED]"
_MAX_DETAIL_DEPTH = 5
_MAX_DETAIL_ITEMS = 50
_MAX_DETAIL_STRING = 1024

_SECRET_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[^\s,;]+"),
    re.compile(r"purp_(?:test|live)_[A-Za-z0-9_-]{11}_[A-Za-z0-9_-]{43}"),
    re.compile(r"purp_[0-9a-fA-F]{8}\.[A-Za-z0-9_-]{43}"),
    re.compile(
        r"(?i)\b([A-Z][A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD))\s*=\s*([^\s,;]+)"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_-])sk-(?:"
        r"[A-Za-z0-9]{32,}"
        r"|(?:proj|svcacct)-[A-Za-z0-9_-]{24,}"
        r"|ant-(?:api\d{2}|admin\d{2})-[A-Za-z0-9_-]{24,}"
        r")(?![A-Za-z0-9_-])"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_-])(?:"
        r"AIza[A-Za-z0-9_-]{35}"
        r"|hf_[A-Za-z0-9]{20,}"
        r"|gsk_[A-Za-z0-9]{20,}"
        r"|sk-or-v1-[A-Za-z0-9_-]{32,}"
        r")(?![A-Za-z0-9_-])"
    ),
    # Credentials embedded in a connection URI (e.g. a database DSN
    # ``postgresql://user:password@host/db``): strip the ``user:pass@`` part
    # wherever such a URI appears in text (Plan 6A.1 Group 3).
    re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)[^\s:/@]+:[^\s:/@]+@"),
)
# A field NAME is sensitive if it CONTAINS any of these tokens anywhere (not
# only as a suffix). Case-insensitive, and ``[_-]?`` plus the (?i) flag cover
# snake_case, kebab-case, and camelCase (private_key / private-key / privateKey).
# Matching anywhere deliberately over-redacts field names like ``x_api_key_2``
# rather than risk leaking a credential — the fail-safe direction. This governs
# field-NAME redaction only; value-pattern redaction (_SECRET_PATTERNS) is
# unchanged and remains the second line of defense.
_SENSITIVE_FIELD = re.compile(
    r"(?i)(?:authorization|bearer|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"token|token_hash|secret|password|plaintext|pepper|key_hash|"
    # Raw signing material must never reach audit logs (live-trading Plan 1/2).
    r"private[_-]?key|signing[_-]?key|mnemonic|seed[_-]?phrase|seed|credential|"
    # Plan 6A.1 Group 3 — envelope-encryption + venue-signing custody material,
    # signed payloads/signature material, screening/eligibility evidence, and
    # database connection strings. Field-NAME redaction (over-redacts on purpose).
    r"data[_-]?encryption[_-]?key|encryption[_-]?key|wrapped[_-]?key|wrapping[_-]?key|"
    r"(?:^|[_-])(?:dek|kek)(?:$|[_-])|"
    r"signature|signed[_-]?tx|signed[_-]?payload|tx[_-]?info|call[_-]?data|"
    r"eligibility[_-]?evidence|screening[_-]?evidence|sanctions|screening[_-]?match|match[_-]?detail|"
    r"database[_-]?url|dsn|connection[_-]?string)"
)


def _redact_text(value: str) -> str:
    normalized = "".join(
        character
        if unicodedata.category(character) not in {"Cc", "Cf"}
        else " "
        for character in value
    )
    redacted = _SECRET_PATTERNS[0].sub("Bearer " + _REDACTED, normalized)
    redacted = _SECRET_PATTERNS[1].sub(_REDACTED, redacted)
    redacted = _SECRET_PATTERNS[2].sub(_REDACTED, redacted)
    redacted = _SECRET_PATTERNS[3].sub(lambda match: f"{match.group(1)}={_REDACTED}", redacted)
    redacted = _SECRET_PATTERNS[4].sub(_REDACTED, redacted)
    redacted = _SECRET_PATTERNS[5].sub(_REDACTED, redacted)
    # URI-embedded credentials: keep the scheme, drop ``user:pass@``.
    return _SECRET_PATTERNS[6].sub(lambda match: f"{match.group(1)}{_REDACTED}@", redacted)


def contains_secret(value: str) -> bool:
    """Return whether redaction recognizes secret-shaped material in text."""
    return _redact_text(value) != value


def redact_secrets(value: Any) -> Any:
    """Return a recursively redacted copy without mutating the caller's value."""
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            safe_key = str(redact_secrets(key))
            redacted[safe_key] = (
                _REDACTED if _SENSITIVE_FIELD.search(safe_key) else redact_secrets(item)
            )
        return redacted
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_secrets(item) for item in value)
    if isinstance(value, set):
        return {redact_secrets(item) for item in value}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(str(value))


def _bounded_text(value: str) -> str:
    value = _redact_text(value)
    if len(value) <= _MAX_DETAIL_STRING:
        return value
    return value[:_MAX_DETAIL_STRING] + "...[TRUNCATED]"


def _bounded(value: Any, depth: int) -> Any:
    if depth >= _MAX_DETAIL_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return _bounded_text(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else "[NON-FINITE FLOAT]"
    if isinstance(value, int):
        # Python intentionally refuses decimal conversion of enormous integers;
        # letting one reach JSONResponse would turn a stable error into a 500.
        if value.bit_length() > 4096:
            return "[INTEGER TOO LARGE]"
        return value
    if isinstance(value, Mapping):
        bounded: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_DETAIL_ITEMS:
                bounded["_truncated"] = True
                break
            full_key = _redact_text(str(key))
            is_sensitive = _SENSITIVE_FIELD.search(full_key)
            safe_key = _bounded_text(full_key)
            bounded[safe_key] = (
                _REDACTED
                if is_sensitive
                else _bounded(item, depth + 1)
            )
        return bounded
    if isinstance(value, (list, tuple)):
        items = value[: _MAX_DETAIL_ITEMS + 1]
        bounded_items = [
            _bounded(item, depth + 1) for item in items[:_MAX_DETAIL_ITEMS]
        ]
        if len(items) > _MAX_DETAIL_ITEMS:
            bounded_items.append("[TRUNCATED]")
        return bounded_items
    if isinstance(value, set):
        items = list(islice(iter(value), _MAX_DETAIL_ITEMS + 1))
        bounded_items = [
            _bounded(item, depth + 1) for item in items[:_MAX_DETAIL_ITEMS]
        ]
        if len(items) > _MAX_DETAIL_ITEMS:
            bounded_items.append("[TRUNCATED]")
        return bounded_items
    return _bounded_text(str(value))


def redact_bounded_details(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Redact secrets and bound depth, width, and string size for error/storage use."""
    bounded = _bounded(value if value is not None else {}, 0)
    return bounded if isinstance(bounded, dict) else {}
