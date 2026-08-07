"""Typed Lighter venue errors (Plan 2).

Separates the failure modes a caller must distinguish: authentication,
rate limiting, stale/malformed responses, unavailable markets, temporary
outages, and business (AppErr) rejections. Reconciliation and the execution
gateway branch on these types rather than parsing strings.
"""
from __future__ import annotations


class LighterError(Exception):
    """Base class for all Lighter venue errors."""


class LighterAuthError(LighterError):
    """Authentication/authorization failure (bad or missing token/key)."""


class LighterRateLimited(LighterError):
    """HTTP 429. Carries the server's Retry-After (seconds) when provided."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LighterStaleResponse(LighterError):
    """The response is present but too old to act on (freshness gate)."""


class LighterUnavailableMarket(LighterError):
    """The requested market is paused, removed, or unknown."""


class LighterMalformedResponse(LighterError):
    """The response could not be parsed into the expected typed shape."""


class LighterTemporaryOutage(LighterError):
    """A transient transport/5xx/timeout condition; the caller may back off."""


class LighterBusinessError(LighterError):
    """A venue AppErr business rejection (contract §7)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.venue_message = message


# AppErr codes (contract §7) that map to a more specific typed error.
_AUTH_CODES = frozenset({21108, 21109, 21110, 21120, 21136})
_ACCOUNT_CODES = frozenset({21100, 21102, 21103, 21107})
# Validation code 20001 is returned for a missing/empty auth param (confirmed
# live on the RH testnet for authenticated reads) — treat as an auth failure.
_MISSING_AUTH_CODES = frozenset({20001})


def classify_business_error(code: int, message: str) -> LighterError:
    """Map a venue AppErr code to the most specific typed error."""
    if code == 429:
        return LighterRateLimited(message)
    if code in _AUTH_CODES or code in _MISSING_AUTH_CODES:
        return LighterAuthError(f"[{code}] {message}")
    return LighterBusinessError(code, message)
