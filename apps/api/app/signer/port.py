"""Signer and read-auth ports with fail-closed defaults (Plan 2).

The production dependency graph stops here. ``SignerPort`` and ``ReadAuthPort``
are protocols; their only shipped implementations refuse to act. A future Plan 3
component provides real implementations behind an isolated boundary. Test code
supplies deterministic fixtures (``app/tests/signer/support.py``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .canonical import CanonicalCancelPayload, CanonicalOrderPayload


class SignerUnavailable(Exception):
    """No signer is available. Signing/submission must not proceed.

    Callers treat this as a safe-stop: the workflow pauses and no order is
    signed or transmitted. It is the production default until Plan 3.
    """


class ReadAuthUnavailable(Exception):
    """No authenticated-read token source is available (safe-stop)."""


@dataclass(frozen=True, slots=True)
class SignedOrderRequest:
    """An already-signed create-order request ready for transmission.

    Carries only the opaque signed blob and references; never a private key.
    """

    payload_hash: str
    tx_type: int
    tx_info: str
    client_order_index: int


@dataclass(frozen=True, slots=True)
class SignedCancelRequest:
    payload_hash: str
    tx_type: int
    tx_info: str
    order_index: int


@runtime_checkable
class SignerPort(Protocol):
    """Signs canonical payloads. Production impl arrives in Plan 3."""

    def sign_order(self, payload: CanonicalOrderPayload) -> SignedOrderRequest: ...

    def sign_cancel(self, payload: CanonicalCancelPayload) -> SignedCancelRequest: ...


@runtime_checkable
class ReadAuthPort(Protocol):
    """Obtains short-lived authenticated-read tokens without exposing keys."""

    def read_token(self, *, account_index: int, api_key_index: int) -> str: ...


class UnavailableSignerPort:
    """Default production signer: refuses to sign anything (fail closed)."""

    _MESSAGE = (
        "signing is unavailable: no isolated signer is installed (Plan 3). "
        "No order can be signed or submitted in Plan 2."
    )

    def sign_order(self, payload: CanonicalOrderPayload) -> SignedOrderRequest:
        raise SignerUnavailable(self._MESSAGE)

    def sign_cancel(self, payload: CanonicalCancelPayload) -> SignedCancelRequest:
        raise SignerUnavailable(self._MESSAGE)


class UnavailableReadAuthPort:
    """Default production read-auth: refuses to mint tokens (fail closed)."""

    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        raise ReadAuthUnavailable(
            "authenticated reads are unavailable: no read-token source is "
            "installed without violating the Plan 3 signer boundary."
        )


def require_signer(port: SignerPort | None) -> SignerPort:
    """Return the signer or raise ``SignerUnavailable``. No default, no mock."""
    if port is None:
        raise SignerUnavailable(
            "no signer configured; refusing to proceed (Plan 2 cannot sign)."
        )
    return port


def require_read_auth(port: ReadAuthPort | None) -> ReadAuthPort:
    """Return the read-auth port or raise ``ReadAuthUnavailable``."""
    if port is None:
        raise ReadAuthUnavailable("no read-auth port configured; refusing to proceed.")
    return port
