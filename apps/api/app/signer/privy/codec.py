"""Lighter payload codec seam (Plan 6).

Turning a canonical order into the EXACT bytes Lighter hashes + the EXACT
signature encoding Lighter accepts (r/s/recovery, low-s, tx_type/tx_info) is an
official-protocol fact that must be proven with a known-answer test against the
real venue (see docs/live-trading/plan6-privy-lighter-compat.md). Until that
proof pins the algorithm, the production codec is FAIL-CLOSED.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..canonical import CanonicalCancelPayload, CanonicalOrderPayload


class LighterCodecUnverified(Exception):
    """The Lighter hashing/signature encoding is not yet verified (fail closed)."""


@runtime_checkable
class LighterPayloadCodec(Protocol):
    def order_hash(self, payload: CanonicalOrderPayload) -> str: ...
    def cancel_hash(self, payload: CanonicalCancelPayload) -> str: ...
    def encode_order_signature(self, payload: CanonicalOrderPayload, signature_hex: str) -> tuple[int, str]: ...
    def encode_cancel_signature(self, payload: CanonicalCancelPayload, signature_hex: str) -> tuple[int, str]: ...


class UnverifiedLighterCodec:
    """Production default until the compatibility proof pins the exact algorithm."""

    _MSG = (
        "Lighter hash/signature encoding is unverified; a known-answer test against "
        "the official Lighter testnet SDK must pin it before signing (blocked on "
        "official protocol facts)."
    )

    def order_hash(self, payload: CanonicalOrderPayload) -> str:
        raise LighterCodecUnverified(self._MSG)

    def cancel_hash(self, payload: CanonicalCancelPayload) -> str:
        raise LighterCodecUnverified(self._MSG)

    def encode_order_signature(self, payload, signature_hex):
        raise LighterCodecUnverified(self._MSG)

    def encode_cancel_signature(self, payload, signature_hex):
        raise LighterCodecUnverified(self._MSG)
