"""Canonical signer payloads — re-exported from the shared trading-core package.

The implementation lives in ``purp_trading_core.canonical`` so the API and the
isolated signer enforce the byte-identical contract. This shim preserves the
historical ``app.signer.canonical`` import path.
"""
from purp_trading_core.canonical import (  # noqa: F401
    CanonicalCancelPayload,
    CanonicalOrderPayload,
    ProtectedOrderViolation,
    canonical_hash,
)

__all__ = [
    "CanonicalCancelPayload",
    "CanonicalOrderPayload",
    "ProtectedOrderViolation",
    "canonical_hash",
]
