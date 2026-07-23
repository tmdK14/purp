"""The stable vocabulary of risk rejection reasons.

Every deterministic risk rule that rejects a trade intent does so with exactly
one of these codes. The set is deliberately closed and the *string values are a
wire contract*: they are surfaced to agent runtimes, persisted on
``RiskDecision`` rows, and read by dashboards, so a value may be added but an
existing one must never be renamed or repurposed. That is why the enum is a
``str`` enum whose value equals its member name -- the name and the serialized
form can never drift apart.

The 21 codes here are the full V1 vocabulary. One of them
(``RUNTIME_DISCONNECTED``) is not produced by any of the 25 pure rules in this
package: it belongs to the risk-state transitions a later task owns (a runtime
that drops its heartbeat forces the vault close-only). It lives in this enum
anyway so the vocabulary has a single home and the state machine and the rules
speak the same language.
"""
from __future__ import annotations

from enum import Enum


class RiskRejectionCode(str, Enum):
    """A stable, serialization-safe reason a trade intent was rejected.

    ``str`` subclass so the value is directly JSON-serializable and comparable
    to a plain string, and every value equals its member name so the wire form
    is impossible to change by accident.
    """

    AGENT_PAUSED = "AGENT_PAUSED"
    DEPLOYMENT_NOT_RUNNING = "DEPLOYMENT_NOT_RUNNING"
    RUNTIME_DISCONNECTED = "RUNTIME_DISCONNECTED"
    VAULT_PAUSED = "VAULT_PAUSED"
    STALE_MARKET_DATA = "STALE_MARKET_DATA"
    MARKET_NOT_ALLOWED = "MARKET_NOT_ALLOWED"
    ORDER_TYPE_NOT_ALLOWED = "ORDER_TYPE_NOT_ALLOWED"
    INVALID_ORDER = "INVALID_ORDER"
    MAX_ORDER_EXCEEDED = "MAX_ORDER_EXCEEDED"
    MAX_POSITION_EXCEEDED = "MAX_POSITION_EXCEEDED"
    MAX_MARKET_EXPOSURE_EXCEEDED = "MAX_MARKET_EXPOSURE_EXCEEDED"
    MAX_TOTAL_EXPOSURE_EXCEEDED = "MAX_TOTAL_EXPOSURE_EXCEEDED"
    MAX_LEVERAGE_EXCEEDED = "MAX_LEVERAGE_EXCEEDED"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    DAILY_LOSS_LIMIT = "DAILY_LOSS_LIMIT"
    DRAWDOWN_LIMIT = "DRAWDOWN_LIMIT"
    SLIPPAGE_TOO_HIGH = "SLIPPAGE_TOO_HIGH"
    RATE_LIMIT = "RATE_LIMIT"
    COOLDOWN_ACTIVE = "COOLDOWN_ACTIVE"
    CLOSE_ONLY_MODE = "CLOSE_ONLY_MODE"
    DUPLICATE_INTENT = "DUPLICATE_INTENT"


__all__ = ["RiskRejectionCode"]
