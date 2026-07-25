"""Structured JSON logging for the API and worker processes.

Phase 6 WS3 Task 2. Every record `log_event` emits is one JSON object written
to stdout: canonical fields (`timestamp`, `severity`, `event`, `message`,
`service`, `environment`, and `request_id` when available) plus a bounded,
redacted set of correlation fields the caller passes in.

D3 (approved spec): logs never carry a wallet-derived identity. `user_id`,
`wallet`, `address`, and `actor_id` are stripped unconditionally, regardless
of what a caller passes -- correlate via `request_id` / `principal_type` /
`endpoint_group` / `job` / `result` / `error_code` instead. Investor amounts
are never logged either: any top-level field whose name looks monetary
(contains `amount`, `usd`, `balance`, `nav`, `notional`, or `shares`) is
dropped outright by `log_event`, not just by convention.

Redaction (`redact_secrets` / `redact_bounded_details` from `v1/redaction.py`)
runs BEFORE JSON serialization, and 0x-prefixed 40-hex wallet shapes are
stripped in addition to the secret-shaped patterns those helpers already
cover. `log_event` never raises into the caller: a formatter/serialization
failure is swallowed so a broken log line can never break a request or a job
loop.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from ..redaction import redact_bounded_details, redact_secrets

__all__ = [
    "REQUEST_ID",
    "configure_logging",
    "get_logger",
    "log_event",
    "resolve_request_id",
]

# Set by a middleware in `main.py` (and mirrored by the worker's job loops)
# so `log_event` can stamp every record emitted while handling one request
# with the same correlation ID, without threading it through every call site.
REQUEST_ID: ContextVar[str | None] = ContextVar("purp_request_id", default=None)

_SEVERITY_TO_LEVEL = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

# D3: never present in a log record, regardless of what a caller passes.
_FORBIDDEN_FIELDS = frozenset({"user_id", "wallet", "address", "actor_id"})

# Payload-shaped fields dropped outright (not merely bounded/truncated) --
# a truncated body/prompt can still leak its sensitive prefix.
_DROPPED_FIELDS = frozenset(
    {
        "body",
        "raw_body",
        "request_body",
        "response",
        "response_body",
        "prompt",
        "strategy_prompt",
        "cookie",
        "cookies",
    }
)

# "Never log investor amounts" gate: a top-level field name that looks
# monetary is dropped outright, regardless of its value or type, so the rule
# holds even if a call site forgets the convention. Deliberately narrow
# (substring match on a short, amount-specific vocabulary) so it does not
# reach into legitimate bounded metric labels such as `endpoint_group` or
# `job`.
_AMOUNT_FIELD_MARKERS = ("amount", "usd", "balance", "nav", "notional", "shares")


def _is_amount_shaped(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _AMOUNT_FIELD_MARKERS)


_WALLET_RE = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# Same bounded shape as `errors.py::request_id`'s minted IDs, so a valid
# client-supplied `x-request-id` (used only for cross-service log
# correlation -- never for the trusted response header/error envelope,
# which stays server-minted per the existing runtime security contract)
# cannot inject arbitrary or oversized text into structured logs.
_REQUEST_ID_SHAPE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_MAX_MESSAGE_LENGTH = 512
_MAX_EVENT_LENGTH = 200

_SERVICE = "unknown"
_ENVIRONMENT = "unknown"


def _timestamp() -> str:
    """UTC RFC3339 timestamp with millisecond precision and a literal `Z`."""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _strip_wallets(value: Any) -> Any:
    if isinstance(value, str):
        return _WALLET_RE.sub("[REDACTED-ADDR]", value)
    if isinstance(value, dict):
        return {key: _strip_wallets(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strip_wallets(item) for item in value]
    return value


def _bounded_message(message: Any) -> str:
    text = redact_secrets(str(message))
    text = _WALLET_RE.sub("[REDACTED-ADDR]", text)
    if len(text) > _MAX_MESSAGE_LENGTH:
        return text[:_MAX_MESSAGE_LENGTH] + "...[TRUNCATED]"
    return text


def resolve_request_id(candidate: str | None) -> str:
    """Return a safe, bounded request ID: the candidate if well-shaped, else fresh.

    Mirrors `errors.py::request_id`'s minted format (`req_` + 32 hex chars) so a
    freshly minted ID here is indistinguishable from one minted there. Only a
    tightly bounded `[A-Za-z0-9_-]{1,64}` inbound value is ever accepted --
    anything else (wrong shape, too long, control characters) is replaced.
    """
    if candidate and _REQUEST_ID_SHAPE.fullmatch(candidate):
        return candidate
    return f"req_{secrets.token_hex(16)}"


class _JsonFormatter(logging.Formatter):
    """Fallback JSON envelope for any record that did not go through `log_event`.

    `log_event` pre-serializes its own JSON and marks the record with
    `purp_pretty=True`; this formatter passes that straight through. Anything
    else (a library logging through the stdlib `logging` module directly,
    e.g. uvicorn) still comes out as one JSON object per line.
    """

    def format(self, record: logging.LogRecord) -> str:
        if getattr(record, "purp_pretty", False):
            return record.getMessage()
        try:
            message = _bounded_message(record.getMessage())
        except Exception:  # noqa: BLE001 - formatting must never raise
            message = "[unformattable log message]"
        payload: dict[str, Any] = {
            "timestamp": _timestamp(),
            "severity": record.levelname,
            "event": f"log.{record.name}",
            "message": message,
            "service": _SERVICE,
            "environment": _ENVIRONMENT,
        }
        request_id = REQUEST_ID.get()
        if request_id:
            payload["request_id"] = request_id
        try:
            return json.dumps(payload, default=str)
        except Exception:  # noqa: BLE001 - never let a stray record kill logging
            return '{"severity": "ERROR", "event": "log.formatter.failed"}'


def configure_logging(*, service: str, environment: str) -> None:
    """Install a JSON formatter on the root logger, writing to stdout.

    Idempotent: safe to call more than once (each call replaces the prior
    handler set), which keeps tests that call it per-case isolated.
    """
    global _SERVICE, _ENVIRONMENT
    _SERVICE = service
    _ENVIRONMENT = environment

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger,
    severity: str,
    event: str,
    message: str,
    **fields: Any,
) -> None:
    """Emit one structured JSON log record.

    Redacts `message` and `fields` (secrets, then wallet shapes, then bounds
    depth/width/string size) BEFORE serialization, drops payload-shaped and
    identity fields outright, and never raises into the caller: any failure
    (a bad field, a broken formatter, a full disk) is swallowed so logging can
    never break the request path or a job loop.
    """
    try:
        level = _SEVERITY_TO_LEVEL.get(str(severity).upper(), logging.INFO)
        safe_fields: dict[str, Any] = {
            key: value
            for key, value in fields.items()
            if key not in _FORBIDDEN_FIELDS
            and key not in _DROPPED_FIELDS
            and not _is_amount_shaped(key)
        }
        safe_fields = redact_secrets(safe_fields)
        safe_fields = redact_bounded_details(safe_fields)
        safe_fields = _strip_wallets(safe_fields)
        for forbidden in _FORBIDDEN_FIELDS:
            safe_fields.pop(forbidden, None)

        canonical: dict[str, Any] = {
            "timestamp": _timestamp(),
            "severity": str(severity).upper(),
            "event": str(event)[:_MAX_EVENT_LENGTH],
            "message": _bounded_message(message),
            "service": _SERVICE,
            "environment": _ENVIRONMENT,
        }
        request_id = REQUEST_ID.get()
        if request_id:
            canonical["request_id"] = request_id

        # `safe_fields` comes from caller-supplied kwargs. Apply it FIRST, then
        # the canonical fields LAST, so a caller passing e.g. `service=` or
        # `timestamp=` or `request_id=` as a context kwarg can never shadow the
        # real canonical value -- the canonical value always wins.
        record: dict[str, Any] = {}
        record.update(safe_fields)
        record.update(canonical)
        for forbidden in _FORBIDDEN_FIELDS:
            record.pop(forbidden, None)

        serialized = json.dumps(record, default=str)
        logger.log(level, serialized, extra={"purp_pretty": True})
    except Exception:  # noqa: BLE001 - a broken log line must never break the caller
        try:
            sys.stderr.write("purp.observability: log_event failed to emit a record\n")
        except Exception:  # noqa: BLE001
            pass
