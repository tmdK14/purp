"""Verified-contract registry access (Plan 4) — fail closed.

Deposit-intent construction may only use a ``VERIFIED`` registry entry whose
fields are internally consistent. Mainnet and testnet entries are independent.
While the testnet-deposit boundary is unresolved, testnet entries stay
``UNVERIFIED`` and this gate refuses to return them, so testnet deposit-intent
construction cannot proceed.
"""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from app.trading.models.funding import VerifiedContractRegistry


class RegistryUnverified(Exception):
    """No VERIFIED, internally-consistent registry entry is available (safe-stop)."""


def _is_internally_consistent(e: VerifiedContractRegistry) -> bool:
    return (
        e.status == "VERIFIED"
        and bool(e.token_address)
        and bool(e.zklighter_address)
        and bool(e.deposit_selector)
        and bool(e.contract_code_hash)
        and bool(e.evidence_hash)
        and e.token_decimals >= 0
        and e.verified_at is not None
    )


def verified_entry(
    session: Session, *, environment: str, chain_id: int, token_address: str
) -> VerifiedContractRegistry:
    """Return the single VERIFIED, consistent entry, or raise ``RegistryUnverified``."""
    rows = session.exec(
        select(VerifiedContractRegistry).where(
            VerifiedContractRegistry.environment == environment,
            VerifiedContractRegistry.chain_id == chain_id,
            VerifiedContractRegistry.token_address == token_address,
            VerifiedContractRegistry.status == "VERIFIED",
        )
    ).all()
    consistent = [e for e in rows if _is_internally_consistent(e)]
    if not consistent:
        raise RegistryUnverified(
            f"no VERIFIED contract registry entry for environment={environment} "
            f"chain_id={chain_id} token={token_address}; deposit intents are "
            "disabled (fail closed)"
        )
    if len(consistent) > 1:
        # The partial-unique index makes this unreachable in the DB, but never
        # guess which contract to trust.
        raise RegistryUnverified("ambiguous VERIFIED registry entries; refusing to proceed")
    return consistent[0]
