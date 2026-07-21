"""Secret redaction and size bounds for externally visible runtime data."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


_REDACTED = "[REDACTED]"
_MAX_DETAIL_DEPTH = 5
_MAX_DETAIL_ITEMS = 50
_MAX_DETAIL_STRING = 1024

_SECRET_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[^\s,;]+"),
    re.compile(r"\bpurp_(?:test|live)_[A-Za-z0-9_-]{11}_[A-Za-z0-9_-]{43}\b"),
    re.compile(r"\bpurp_[0-9a-fA-F]{8}\.[A-Za-z0-9_-]{43}\b"),
    re.compile(
        r"(?i)\b([A-Z][A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD))\s*=\s*([^\s,;]+)"
    ),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]+\b"),
)
_SENSITIVE_FIELD = re.compile(
    r"(?i)(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"token|token_hash|secret|password|plaintext|pepper|key_hash)$"
)


def _redact_text(value: str) -> str:
    redacted = _SECRET_PATTERNS[0].sub("Bearer " + _REDACTED, value)
    redacted = _SECRET_PATTERNS[1].sub(_REDACTED, redacted)
    redacted = _SECRET_PATTERNS[2].sub(_REDACTED, redacted)
    redacted = _SECRET_PATTERNS[3].sub(lambda match: f"{match.group(1)}={_REDACTED}", redacted)
    return _SECRET_PATTERNS[4].sub(_REDACTED, redacted)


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
    return value


def _bounded(value: Any, depth: int) -> Any:
    if depth >= _MAX_DETAIL_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, str):
        if len(value) <= _MAX_DETAIL_STRING:
            return value
        return value[:_MAX_DETAIL_STRING] + "...[TRUNCATED]"
    if value is None or isinstance(value, (bool, float)):
        return value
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
            bounded[_bounded(str(key), depth + 1)] = _bounded(item, depth + 1)
        return bounded
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        bounded_items = [_bounded(item, depth + 1) for item in items[:_MAX_DETAIL_ITEMS]]
        if len(items) > _MAX_DETAIL_ITEMS:
            bounded_items.append("[TRUNCATED]")
        return bounded_items
    return _bounded(str(value), depth + 1)


def redact_bounded_details(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Redact secrets and bound depth, width, and string size for error/storage use."""
    redacted = redact_secrets(dict(value or {}))
    bounded = _bounded(redacted, 0)
    return bounded if isinstance(bounded, dict) else {}
