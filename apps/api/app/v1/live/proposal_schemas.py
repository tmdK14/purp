"""Projection + input schemas for the trade-proposal surface (Plan 7, Phase 3A).

Explicit API projections — never ORM models. Every monetary/quantity field is a
canonical decimal string (:func:`app.v1.money.qs`) on output and a *string* on
input (so a JSON number can never smuggle a binary float artifact into an exact
decimal). ``proposal_id`` / ``client_order_id`` / ``state`` / ``idempotency_key``
are server-derived and are never accepted from the client. The raw idempotency
key and canonical payload hash are never exposed; only a non-reversible
fingerprint appears in the transition log.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposalCreateIn(_In):
    """Create a proposal from an already-computed strategy result.

    ``environment`` and the owning agent come from the authorized route context,
    not the body. Exactly one of ``expires_at`` / ``ttl_seconds`` may be given;
    if neither is provided a short default TTL is applied.
    """

    market_id: int
    market: str
    side: Literal["buy", "sell"]
    order_type: str
    time_in_force: str
    reduce_only: bool = False
    quantity: str
    price: Optional[str] = None
    stop_price: Optional[str] = None
    take_profit_price: Optional[str] = None
    rationale: str = ""
    confidence: Optional[str] = None
    strategy_version_id: int
    strategy_run_id: Optional[str] = None
    market_snapshot_id: Optional[str] = None
    risk_decision_id: Optional[str] = None
    approval_mode: Literal["MANUAL", "AUTONOMOUS"] = "MANUAL"
    expires_at: Optional[datetime] = None
    ttl_seconds: Optional[int] = None
    correlation_id: str = ""


class ProposalApproveIn(_In):
    # Approval mode is fixed by the proposal; this body carries no override.
    note: Optional[str] = None


class ProposalRejectIn(_In):
    reason: Optional[str] = None


class ProposalCancelIn(_In):
    reason: Optional[str] = None


class ProposalOut(_Out):
    proposal_id: str
    agent_id: int
    environment: str
    market: str
    market_id: int
    side: str
    order_type: str
    time_in_force: str
    reduce_only: bool
    quantity: str
    price: Optional[str]
    stop_price: Optional[str]
    take_profit_price: Optional[str]
    rationale: str
    confidence: Optional[str]
    state: str
    approval_mode: str
    client_order_id: str
    strategy_run_id: Optional[str]
    market_snapshot_id: Optional[str]
    risk_decision_id: Optional[str]
    generated_at: datetime
    expires_at: datetime
    approved_at: Optional[datetime]
    rejected_at: Optional[datetime]
    cancelled_at: Optional[datetime]
    expired_at: Optional[datetime]
    is_expired: bool
    submission_disabled: bool = True


class ProposalListOut(_Out):
    items: list[ProposalOut]
    total: int
    limit: int
    offset: int


class ProposalCreateResultOut(_Out):
    """The create response: the (possibly pre-existing) proposal + dedup info."""

    proposal: ProposalOut
    created: bool
    duplicate_reason: Optional[str] = None


class PreparedPreviewOut(_Out):
    """The sanitized, non-submitting prepared-order preview."""

    submission_disabled: bool = True
    environment: Optional[str] = None
    signing_domain_chain_id: Optional[int] = None
    market_id: Optional[int] = None
    symbol: Optional[str] = None
    side: Optional[str] = None
    order_type: Optional[str] = None
    order_type_code: Optional[int] = None
    time_in_force: Optional[str] = None
    time_in_force_code: Optional[int] = None
    reduce_only: Optional[bool] = None
    base_amount: Optional[str] = None
    price: Optional[str] = None
    base_ticks: Optional[int] = None
    price_ticks: Optional[int] = None
    client_order_index: Optional[int] = None


class ProposalTransitionOut(_Out):
    prev_state: Optional[str]
    new_state: str
    actor_type: str
    reason_code: str
    idempotency_key_fingerprint: Optional[str]
    correlation_id: str
    via_reconciliation: bool
    created_at: datetime


class ProposalHistoryOut(_Out):
    items: list[ProposalTransitionOut]
    total: int
    limit: int
    offset: int


__all__ = [
    "ProposalCreateIn",
    "ProposalApproveIn",
    "ProposalRejectIn",
    "ProposalCancelIn",
    "ProposalOut",
    "ProposalListOut",
    "ProposalCreateResultOut",
    "PreparedPreviewOut",
    "ProposalTransitionOut",
    "ProposalHistoryOut",
]
