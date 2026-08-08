"""Request/response schemas for the runtime → proposal bridge (Plan 7).

An external agent runtime drives the SAME non-submitting proposal lifecycle the
owner UI uses, but authenticated by its runtime credential rather than a wallet
session. Response projections reuse the authoritative ``/v1/live`` proposal
schemas (:mod:`app.v1.live.proposal_schemas`) so there is exactly one wire shape
for a ``TradeProposal`` across the product. Monetary/quantity fields are decimal
*strings* on input so a JSON number can never smuggle a binary-float artifact
into an exact decimal. ``proposal_id`` / ``client_order_id`` / ``state`` and the
owning agent are server-derived and are never accepted from the runtime body.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

from app.v1.live.proposal_schemas import PreparedPreviewOut, ProposalOut


class RuntimeProposalCreateRequest(BaseModel):
    """A strategy-originated action a runtime asks Purp to turn into a proposal.

    ``environment``, the owning agent, and the strategy version all come from the
    authenticated runtime principal — never the body. Exactly one of
    ``expires_at`` / ``ttl_seconds`` may be given; if neither is provided a short
    default TTL is applied server-side. ``decision_id`` optionally links a
    previously recorded runtime decision (:class:`V1AgentDecision`) so the
    rationale trail stays visible server-side; it is validated to belong to the
    same agent and never used as authoritative risk input.
    """

    model_config = ConfigDict(extra="forbid")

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
    expires_at: Optional[datetime] = None
    ttl_seconds: Optional[int] = None
    decision_id: Optional[int] = None


class RuntimeProposalRiskOut(BaseModel):
    """The authoritative server-side risk verdict for a runtime proposal.

    This is a projection of the persisted :class:`RiskDecision`; the runtime may
    read it but never overrides it. ``decision`` is one of ``ALLOW`` / ``DENY`` /
    ``HALT``. Absence of a decision (``risk_decision_id is None``) means risk has
    not yet been evaluated for the proposal.
    """

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    decision: Optional[str] = None
    scope: Optional[str] = None
    reason_codes: list[str] = []
    summary: str = ""
    risk_decision_id: Optional[str] = None
    evaluated_at: Optional[datetime] = None


class RuntimeProposalCreateResultOut(BaseModel):
    """The create response: the (possibly pre-existing) proposal, dedup info, and
    the authoritative risk verdict evaluated at creation time."""

    model_config = ConfigDict(extra="forbid")

    proposal: ProposalOut
    created: bool
    duplicate_reason: Optional[str] = None
    risk: RuntimeProposalRiskOut


__all__ = [
    "RuntimeProposalCreateRequest",
    "RuntimeProposalRiskOut",
    "RuntimeProposalCreateResultOut",
    "ProposalOut",
    "PreparedPreviewOut",
]
