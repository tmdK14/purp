"""Live-testnet marketplace read model.

Replaces the REMOVED simulated cohort / paper-vault marketplace. This surface now
reads ONLY real, venue-derived persisted records — the authoritative Lighter
API-key bindings and the reconciled venue order/fill ledger. It never computes or
returns synthetic NAV, synthetic PnL, synthetic candles, demo performance, fake
AUM, or any paper fallback. When no Lighter testnet account is configured it
returns an explicit empty ``LIVE_TESTNET_NOT_CONFIGURED`` state (never a 500 and
never fabricated data).

Scope note: this increment removed the runtime marketplace simulation product
only. Every field below is derived from a real database record written by the
live execution / reconciliation path.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from ..database import get_session
from ..trading.models.execution import VenueFill, VenueOrder
from ..config import settings
from ..v1.models import LighterApiKeyBinding

router = APIRouter(prefix="/marketplace", tags=["marketplace"])

def _environment() -> str:
    """The venue environment this deployment surfaces.

    Read from settings rather than pinned to "testnet": the constant predates
    the mainnet pivot, and on a mainnet deployment it filtered out every real
    binding, so the marketplace reported "not configured" while a genuinely
    registered live account existed.
    """
    return settings.lighter_environment


DATA_SOURCE = "lighter"


def _status_configured() -> str:
    return f"LIVE_{_environment().upper()}"


def _status_not_configured() -> str:
    return f"LIVE_{_environment().upper()}_NOT_CONFIGURED"

# Order states that still represent live exposure / an unresolved command. Kept
# local + defensive so a change to the state machine never silently mis-derives.
try:  # pragma: no cover - import shape guard
    from ..trading.domain.states import OrderState

    _TERMINAL = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED", "CLOSED"}
    _OPEN_STATES = {s.name for s in OrderState if s.name not in _TERMINAL}
    _UNKNOWN_STATES = {"UNKNOWN"} & {s.name for s in OrderState}
except Exception:  # pragma: no cover
    _OPEN_STATES = {"POLICY_APPROVED", "SIGNED", "SUBMITTED", "ACKNOWLEDGED", "PARTIALLY_FILLED", "UNKNOWN"}
    _UNKNOWN_STATES = {"UNKNOWN"}


class LiveAgentAccount(BaseModel):
    """One configured live-testnet Lighter account, venue-derived only."""

    agent_id: int
    environment: str
    data_source: str
    lighter_account_index: int
    api_key_index: int
    registration_status: str
    configured: bool
    open_orders: int
    fills: int
    unknown_or_stale: bool
    freshness: str  # ISO timestamp of the latest venue record, or "unknown"


class LiveMarketplaceOut(BaseModel):
    status: str
    environment: str
    data_source: str
    agents: list[LiveAgentAccount]


def _state_name(order: VenueOrder) -> str:
    """Order state as an upper-case name, whether stored as an enum or a string."""
    state = getattr(order, "state", None)
    return getattr(state, "name", str(state)).upper() if state is not None else ""


def _active_testnet_bindings(session: Session) -> list[LighterApiKeyBinding]:
    return list(
        session.exec(
            select(LighterApiKeyBinding).where(
                LighterApiKeyBinding.environment == _environment(),
                LighterApiKeyBinding.status == "ACTIVE",
            )
        ).all()
    )


def _account_view(session: Session, binding: LighterApiKeyBinding) -> LiveAgentAccount:
    acct = binding.lighter_account_index
    # Orders are keyed by the venue sub-account index (itself env-scoped through
    # the testnet-only binding above); VenueOrder has no separate environment col.
    orders = list(
        session.exec(
            select(VenueOrder).where(VenueOrder.venue_account_index == acct)
        ).all()
    )
    open_orders = sum(1 for o in orders if _state_name(o) in _OPEN_STATES)
    unknown = any(_state_name(o) in _UNKNOWN_STATES for o in orders)
    # Fills link to the account only through their venue order (no account column).
    order_ids = [o.id for o in orders if o.id is not None]
    fills = (
        list(session.exec(select(VenueFill).where(VenueFill.venue_order_id.in_(order_ids))).all())
        if order_ids
        else []
    )
    stamps = [getattr(o, "created_at", None) for o in orders if getattr(o, "created_at", None)]
    freshness = max(stamps).astimezone(timezone.utc).isoformat() if stamps else "unknown"
    registration = getattr(binding, "registration_status", "UNREGISTERED")
    return LiveAgentAccount(
        agent_id=binding.agent_id,
        environment=_environment(),
        data_source=DATA_SOURCE,
        lighter_account_index=acct,
        api_key_index=binding.api_key_index,
        registration_status=registration,
        configured=(registration == "REGISTERED"),
        open_orders=open_orders,
        fills=len(fills),
        unknown_or_stale=(unknown or freshness == "unknown"),
        freshness=freshness,
    )


@router.get("/strategies", response_model=LiveMarketplaceOut)
def list_live_accounts(session: Session = Depends(get_session)) -> LiveMarketplaceOut:
    """Live-testnet marketplace: configured Lighter accounts + venue-derived state.

    Returns the explicit empty ``LIVE_TESTNET_NOT_CONFIGURED`` state when no
    testnet account is configured. No synthetic data is ever produced.
    """
    bindings = _active_testnet_bindings(session)
    if not bindings:
        return LiveMarketplaceOut(
            status=_status_not_configured(),
            environment=_environment(),
            data_source=DATA_SOURCE,
            agents=[],
        )
    return LiveMarketplaceOut(
        status=_status_configured(),
        environment=_environment(),
        data_source=DATA_SOURCE,
        agents=[_account_view(session, b) for b in bindings],
    )


@router.get("/strategies/{agent_id}", response_model=LiveAgentAccount)
def live_account_detail(agent_id: int, session: Session = Depends(get_session)) -> LiveAgentAccount:
    """Venue-derived detail for one configured live-testnet account, or 404."""
    binding = session.exec(
        select(LighterApiKeyBinding).where(
            LighterApiKeyBinding.environment == _environment(),
            LighterApiKeyBinding.status == "ACTIVE",
            LighterApiKeyBinding.agent_id == agent_id,
        )
    ).first()
    if binding is None:
        raise HTTPException(status_code=404, detail="live account not configured")
    return _account_view(session, binding)
