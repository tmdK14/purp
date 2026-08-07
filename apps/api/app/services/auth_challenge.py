"""Hardened EIP-191 sign-in challenge (Plan 5 auth hardening).

A pure builder + verifier that binds EVERY security-relevant field into the
signed message: application domain, request origin, wallet address, a one-time
nonce, issued-at, expiry, the intended action, and (optionally) the current
session id. It rejects cross-domain / cross-origin replay, an expired or reused
challenge, a changed wallet, and a changed action.

This is the EIP-191 flow hardened — NOT Privy or SIWE. It is a self-contained,
side-effect-free unit (the caller supplies the nonce store and clock) so it can
be wired into ``issue_nonce``/``verify_signature`` with its migration without
destabilizing the running auth path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional


class ChallengeError(Exception):
    """Raised when a hardened challenge is invalid (safe, typed reason)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class Challenge:
    domain: str
    origin: str
    wallet_address: str
    nonce: str
    issued_at: datetime
    expires_at: datetime
    action: str
    session_id: Optional[str] = None

    def message(self) -> str:
        """The exact human-readable message the wallet signs (EIP-191 text)."""
        lines = [
            f"Sign in to {self.domain}",
            "",
            f"Origin: {self.origin}",
            f"Address: {self.wallet_address.lower()}",
            f"Action: {self.action}",
            f"Nonce: {self.nonce}",
            f"Issued At: {self.issued_at.isoformat()}",
            f"Expires At: {self.expires_at.isoformat()}",
        ]
        if self.session_id is not None:
            lines.append(f"Session: {self.session_id}")
        lines.append("This request will not trigger a blockchain transaction.")
        return "\n".join(lines)


def build_challenge(
    *,
    domain: str,
    origin: str,
    wallet_address: str,
    nonce: str,
    issued_at: datetime,
    expires_at: datetime,
    action: str,
    session_id: Optional[str] = None,
) -> Challenge:
    if expires_at <= issued_at:
        raise ChallengeError("INVALID_CHALLENGE", "expiry must be after issued-at")
    return Challenge(
        domain=domain, origin=origin, wallet_address=wallet_address.lower(),
        nonce=nonce, issued_at=issued_at, expires_at=expires_at, action=action,
        session_id=session_id,
    )


def verify_challenge(
    challenge: Challenge,
    *,
    expected_domain: str,
    allowed_origins: frozenset[str],
    expected_wallet: str,
    expected_action: str,
    now: datetime,
    nonce_seen: Callable[[str], bool],
    recovered_wallet: str,
) -> None:
    """Validate a signed challenge. Raises :class:`ChallengeError` on any failure.

    ``recovered_wallet`` is the address recovered from the signature over
    ``challenge.message()``; the caller performs the ECDSA recovery.
    """
    if challenge.domain != expected_domain:
        raise ChallengeError("DOMAIN_MISMATCH", "challenge domain does not match")
    if challenge.origin not in allowed_origins:
        raise ChallengeError("ORIGIN_MISMATCH", "challenge origin not allowed")
    if challenge.wallet_address.lower() != expected_wallet.lower():
        raise ChallengeError("WALLET_MISMATCH", "challenge wallet does not match")
    if recovered_wallet.lower() != challenge.wallet_address.lower():
        raise ChallengeError("SIGNATURE_MISMATCH", "recovered signer != challenge wallet")
    if challenge.action != expected_action:
        raise ChallengeError("ACTION_MISMATCH", "challenge action does not match")
    if now >= challenge.expires_at:
        raise ChallengeError("EXPIRED", "challenge expired")
    if now < challenge.issued_at:
        raise ChallengeError("NOT_YET_VALID", "challenge issued in the future")
    if nonce_seen(challenge.nonce):
        raise ChallengeError("REPLAYED", "nonce already used")
