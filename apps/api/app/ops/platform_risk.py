"""Aggregate platform-risk state (Plan 7, Phase 4 — read-only).

Composes the Phase 3 risk/reconciliation signals across ALL live agents into one
platform view: modeled exposure, agent counts, and stale/unknown/unreconciled
signals. It invents NO production thresholds — where a hard limit has no approved
value, the corresponding breach status is ``UNKNOWN``/``UNCONFIGURED`` and is
never silently treated as PASS. All money is :class:`~decimal.Decimal`. Read-only;
no mutation, no submission.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlmodel import Session, func, select

__all__ = ["PlatformRiskState", "build_platform_risk", "UNCONFIGURED"]

UNCONFIGURED = "UNCONFIGURED"

# Non-submitting phase: no approved production exposure thresholds exist.
_HALTED = {"STALE", "HALTED"}


@dataclass(frozen=True, slots=True)
class PlatformRiskState:
    environment: Optional[str]
    # Modeled from local proposals only (non-submitting: no real venue positions).
    modeled_gross_exposure: str
    venue_exposure: str
    account_exposure: str
    active_agents: int
    halted_agents: int
    unknown_orders: int
    unreconciled_orders: int
    stale_reconciliations: int
    stale_workers: int
    stale_market_data: str  # UNKNOWN — no configured market-data staleness probe
    # Threshold breach status per metric (UNCONFIGURED until an approved value).
    gross_exposure_threshold: str = UNCONFIGURED
    venue_exposure_threshold: str = UNCONFIGURED
    account_exposure_threshold: str = UNCONFIGURED
    thresholds_configured: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return asdict(self)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def build_platform_risk(
    session: Session, *, environment: Optional[str] = None
) -> PlatformRiskState:
    from app.trading.models.live_agent import LiveAgent
    from app.trading.models.proposals import TradeProposal
    from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat

    def _agent_count(state: str) -> int:
        stmt = select(func.count()).select_from(LiveAgent).where(LiveAgent.state == state)
        if environment:
            stmt = stmt.where(LiveAgent.environment == environment)
        return int(session.exec(stmt).one())

    def _prop_count(state: str) -> int:
        stmt = select(func.count()).select_from(TradeProposal).where(
            TradeProposal.state == state
        )
        if environment:
            stmt = stmt.where(TradeProposal.environment == environment)
        return int(session.exec(stmt).one())

    # Modeled exposure = sum of open/partially-filled proposal notionals. This is
    # a local model, NOT a venue position (submission is disabled).
    open_stmt = select(TradeProposal).where(
        TradeProposal.state.in_(["OPEN", "PARTIALLY_FILLED"])  # type: ignore[attr-defined]
    )
    if environment:
        open_stmt = open_stmt.where(TradeProposal.environment == environment)
    gross = Decimal(0)
    for p in session.exec(open_stmt).all():
        if p.price is not None and p.quantity is not None:
            gross += (p.quantity * p.price).copy_abs()

    # Stale reconciliations: latest run per agent with STALE/HALTED health.
    recon_stmt = select(ReconciliationRun)
    if environment:
        recon_stmt = recon_stmt.where(ReconciliationRun.environment == environment)
    latest_by_agent: dict[int, ReconciliationRun] = {}
    for r in session.exec(recon_stmt.order_by(ReconciliationRun.id.asc())).all():  # type: ignore[attr-defined]
        latest_by_agent[r.live_agent_id or -1] = r
    stale_recon = sum(1 for r in latest_by_agent.values() if r.health in _HALTED)

    # Stale workers: heartbeats explicitly in ERROR (no approved max-age threshold).
    hb_stmt = select(WorkerHeartbeat)
    if environment:
        hb_stmt = hb_stmt.where(WorkerHeartbeat.environment == environment)
    stale_workers = sum(1 for hb in session.exec(hb_stmt).all() if hb.status == "ERROR")

    return PlatformRiskState(
        environment=environment,
        modeled_gross_exposure=str(gross),
        venue_exposure=str(gross),
        account_exposure=str(gross),
        active_agents=_agent_count("ACTIVE"),
        halted_agents=_agent_count("HALTED"),
        unknown_orders=_prop_count("UNKNOWN"),
        unreconciled_orders=_prop_count("RECONCILING"),
        stale_reconciliations=stale_recon,
        stale_workers=stale_workers,
        stale_market_data="UNKNOWN",
        notes=(
            "exposure is modeled from local proposals only (submission disabled; "
            "no venue positions)",
            "no approved production exposure thresholds are configured",
        ),
    )
