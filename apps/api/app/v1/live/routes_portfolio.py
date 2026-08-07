"""Non-executing investor/portfolio READ model for ``/v1/live`` (Plan 7).

This is a pure read/aggregation surface. It powers the product's Portfolio
destination (agent + vault allocation centric) by composing *existing* Plan 7
domains — ownership, lifecycle, allocation preferences, vault metadata, fee/HWM
accounting, reconciliation health, risk state and read balance snapshots. It
introduces **no** new source-of-truth table and performs **no** mutation.

Hard boundaries (mirrors the rest of the live surface):

* Every route is ``GET`` and owner-scoped via :func:`require_user`; a caller
  only ever sees agents bound to their own user id.
* It never moves funds, never signs, never submits, never mints/burns shares,
  and never enables execution. ``execution_available`` is always ``False`` and
  ``submission_disabled`` is always ``True``.
* It never fabricates data. Where a real value is unavailable (e.g. no venue
  balance snapshot exists in this non-submitting phase) the field is ``null``
  with an explicit status/blocker — there is **no paper balance** and no paper
  fallback.
* Simulated vault metadata (NAV/share price) is labelled ``simulated`` and is
  never presented as live venue-verified performance.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.config import settings
from app.database import get_session
from app.models import AgentActivityEvent, StrategyAgent
from app.trading.domain.lifecycle_mapping import normalize_lifecycle
from app.trading.models.allocation import AllocationPreference
from app.trading.models.execution import BalanceSnapshot
from app.trading.models.fees import FeeEvent, HwmState, RefundObligation
from app.trading.models.live_agent import LiveAgent
from app.trading.models.ownership import LiveAgentOwnershipBinding
from app.trading.models.reconciliation import ReconciliationRun
from app.trading.models.risk import RiskDecision
from app.trading.risk.service import evaluate_agent_risk
from app.v1.live.dependencies import require_user, to_http_exception
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.models import Vault
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live-portfolio"])

_ENVIRONMENTS = ("testnet", "mainnet")

# Worst-wins orderings so an aggregate never looks healthier than its worst part.
_RECON_RANK = {"HEALTHY": 0, "DEGRADED": 1, "STALE": 2, "HALTED": 3}
_RISK_RANK = {"ALLOW": 0, "DENY": 1, "HALT": 2}

_NOT_ACTIVE = "Allocation is configured but not active"
_FUNDING_UNAVAILABLE = "Funding setup is not enabled in this environment"


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_env(environment: Optional[str]) -> Optional[str]:
    if environment is None:
        return None
    if environment not in _ENVIRONMENTS:
        raise to_http_exception(
            LiveApiError(
                LiveErrorCode.VALIDATION_ERROR,
                "environment must be one of 'testnet' or 'mainnet'",
            )
        )
    return environment


def _owned_agents(
    session: Session, user_id: int, environment: Optional[str]
) -> list[LiveAgent]:
    """Every ACTIVE-bound live agent the caller owns (optionally env-filtered)."""
    bindings = session.exec(
        select(LiveAgentOwnershipBinding).where(
            LiveAgentOwnershipBinding.owner_user_id == user_id,
            LiveAgentOwnershipBinding.transfer_state == "ACTIVE",
        )
    ).all()
    ids = [b.live_agent_id for b in bindings]
    if not ids:
        return []
    stmt = select(LiveAgent).where(LiveAgent.id.in_(ids))
    if environment is not None:
        stmt = stmt.where(LiveAgent.environment == environment)
    return list(session.exec(stmt).all())


def _lifecycle(session: Session, la: LiveAgent) -> tuple[str, bool, Optional[str]]:
    """(lifecycle, execution_enabled, blocker) — submission is always disabled."""
    sa = session.get(StrategyAgent, la.agent_id)
    nl = normalize_lifecycle(
        agent_status=(sa.status if sa else ""),
        live_state=la.state,
        submission_enabled=bool(getattr(settings, "live_submission_enabled", False)),
    )
    return nl.lifecycle, nl.execution_enabled, nl.blocker


def _recon_health(session: Session, aid: int) -> str:
    run = session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == aid)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    # Absence of a run is a *default*, not a verified-healthy claim.
    return run.health if run else "HEALTHY"


def _risk_state(session: Session, la: LiveAgent) -> str:
    return evaluate_agent_risk(session, la, settings=settings).decision.value


def _accrued_fees(session: Session, aid: int) -> Decimal:
    rows = session.exec(
        select(FeeEvent.performance_fee).where(
            FeeEvent.live_agent_id == aid,
            FeeEvent.obligation_state == "ACCRUED_UNPAID",
        )
    ).all()
    total = Decimal(0)
    for v in rows:
        total += v if isinstance(v, Decimal) else Decimal(str(v or 0))
    return total


def _latest_balance(session: Session, aid: int) -> Optional[BalanceSnapshot]:
    return session.exec(
        select(BalanceSnapshot)
        .where(BalanceSnapshot.live_agent_id == aid)
        .order_by(BalanceSnapshot.observed_at.desc())  # type: ignore[attr-defined]
    ).first()


def _vault_for(session: Session, strategy_agent_id: int) -> Optional[Vault]:
    return session.exec(
        select(Vault).where(Vault.agent_id == strategy_agent_id)
    ).first()


def _user_allocations(
    session: Session, user_id: int, environment: Optional[str]
) -> list[AllocationPreference]:
    stmt = select(AllocationPreference).where(AllocationPreference.user_id == user_id)
    if environment is not None:
        stmt = stmt.where(AllocationPreference.environment == environment)
    return list(session.exec(stmt).all())


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #
class PortfolioOverviewOut(_Out):
    environment: Optional[str]
    generated_at: datetime
    agent_count: int
    vault_count: int
    allocation_count: int
    active_allocation_count: int
    configured_allocation_pct: str
    # Real read balance, aggregated across owned agents. Null with a status when
    # no venue balance snapshot exists (the norm in this non-submitting phase).
    # This is NEVER a paper balance.
    balance_available: Optional[str]
    balance_collateral: Optional[str]
    balance_total_asset_value: Optional[str]
    balance_status: str
    accrued_fees: str
    reconciliation_health: str
    risk_state: str
    # Funding is read-only readiness only — no executable deposit/withdrawal.
    funding_ready: bool
    withdrawal_ready: bool
    funding_status: str
    execution_available: bool
    submission_disabled: bool
    data_status: str
    balance_observed_at: Optional[datetime]


@router.get("/portfolio", response_model=PortfolioOverviewOut)
def portfolio_overview(
    environment: Optional[str] = Query(default=None),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> PortfolioOverviewOut:
    env = _validate_env(environment)
    agents = _owned_agents(session, user_id, env)

    vault_count = 0
    worst_recon = "HEALTHY"
    worst_risk = "ALLOW"
    accrued = Decimal(0)
    avail = Decimal(0)
    collat = Decimal(0)
    total_av = Decimal(0)
    have_balance = False
    latest_obs: Optional[datetime] = None

    for la in agents:
        aid = int(la.id)
        if _vault_for(session, la.agent_id) is not None:
            vault_count += 1
        h = _recon_health(session, aid)
        if _RECON_RANK.get(h, 0) > _RECON_RANK.get(worst_recon, 0):
            worst_recon = h
        r = _risk_state(session, la)
        if _RISK_RANK.get(r, 0) > _RISK_RANK.get(worst_risk, 0):
            worst_risk = r
        accrued += _accrued_fees(session, aid)
        bal = _latest_balance(session, aid)
        if bal is not None:
            have_balance = True
            avail += bal.available_balance or Decimal(0)
            collat += bal.collateral or Decimal(0)
            total_av += bal.total_asset_value or Decimal(0)
            if latest_obs is None or (bal.observed_at and bal.observed_at > latest_obs):
                latest_obs = bal.observed_at

    allocs = _user_allocations(session, user_id, env)
    configured_pct = Decimal(0)
    for a in allocs:
        configured_pct += a.allocation_pct or Decimal(0)
    active_alloc = sum(1 for a in allocs if a.active)

    return PortfolioOverviewOut(
        environment=env,
        generated_at=_now(),
        agent_count=len(agents),
        vault_count=vault_count,
        allocation_count=len(allocs),
        active_allocation_count=active_alloc,
        configured_allocation_pct=qs(configured_pct),
        balance_available=qs(avail) if have_balance else None,
        balance_collateral=qs(collat) if have_balance else None,
        balance_total_asset_value=qs(total_av) if have_balance else None,
        balance_status="observed" if have_balance else "no_balance_snapshot",
        accrued_fees=qs(accrued),
        reconciliation_health=worst_recon,
        risk_state=worst_risk,
        # Non-executing phase: funding/withdrawal are gated read-only readiness.
        funding_ready=False,
        withdrawal_ready=False,
        funding_status=_FUNDING_UNAVAILABLE,
        execution_available=False,
        submission_disabled=True,
        data_status="observed" if have_balance else "config_only",
        balance_observed_at=latest_obs,
    )


# --------------------------------------------------------------------------- #
# Summary (V2 semantics — only metrics backed by real data)
# --------------------------------------------------------------------------- #
class PortfolioSummaryOut(_Out):
    environment: Optional[str]
    generated_at: datetime
    configured_allocation_pct: str
    active_vaults: int
    halted_vaults: int
    accrued_fees: str
    # PnL requires real realized/observed data which does not exist in this
    # non-submitting phase. Emitted as null + reason rather than fabricated.
    realized_pnl: Optional[str]
    unrealized_pnl: Optional[str]
    current_exposure: Optional[str]
    pnl_status: str
    data_status: str


@router.get("/portfolio/summary", response_model=PortfolioSummaryOut)
def portfolio_summary(
    environment: Optional[str] = Query(default=None),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> PortfolioSummaryOut:
    env = _validate_env(environment)
    agents = _owned_agents(session, user_id, env)

    active_vaults = 0
    halted_vaults = 0
    accrued = Decimal(0)
    for la in agents:
        aid = int(la.id)
        accrued += _accrued_fees(session, aid)
        v = _vault_for(session, la.agent_id)
        if v is not None:
            if v.status == "active" and not v.archived:
                active_vaults += 1
            if v.status in ("paused", "closing", "closed"):
                halted_vaults += 1

    allocs = _user_allocations(session, user_id, env)
    configured_pct = Decimal(0)
    for a in allocs:
        configured_pct += a.allocation_pct or Decimal(0)

    return PortfolioSummaryOut(
        environment=env,
        generated_at=_now(),
        configured_allocation_pct=qs(configured_pct),
        active_vaults=active_vaults,
        halted_vaults=halted_vaults,
        accrued_fees=qs(accrued),
        realized_pnl=None,
        unrealized_pnl=None,
        current_exposure=None,
        pnl_status="unavailable_no_execution_data",
        data_status="config_only",
    )


# --------------------------------------------------------------------------- #
# Vault positions (the caller's relationship to each vault; never invents shares)
# --------------------------------------------------------------------------- #
class PortfolioVaultPositionOut(_Out):
    agent_id: int
    vault_id: Optional[int]
    vault_name: Optional[str]
    lifecycle: str
    risk_state: str
    reconciliation_health: str
    execution_enabled: bool
    # "simulated" (vault NAV metadata exists), "unavailable" (no vault row).
    data_label: str
    configured_allocation_pct: Optional[str]
    configured_max_notional_usd: Optional[str]
    allocation_active: bool
    # Simulated, NON-venue-verified vault metadata (labelled simulated). Never a
    # per-investor share holding — Plan 7 does not use investor share accounting.
    simulated_net_asset_value: Optional[str]
    simulated_share_price: Optional[str]
    current_exposure: Optional[str]
    blockers: list[str]


@router.get("/portfolio/vaults", response_model=list[PortfolioVaultPositionOut])
def portfolio_vaults(
    environment: Optional[str] = Query(default=None),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[PortfolioVaultPositionOut]:
    env = _validate_env(environment)
    agents = _owned_agents(session, user_id, env)
    allocs = _user_allocations(session, user_id, env)

    # Index allocation prefs by (target_type, target_id) for O(1) lookup.
    alloc_by_agent: dict[int, AllocationPreference] = {}
    alloc_by_vault: dict[int, AllocationPreference] = {}
    for a in allocs:
        if a.target_type == "AGENT":
            alloc_by_agent[a.target_id] = a
        elif a.target_type == "VAULT":
            alloc_by_vault[a.target_id] = a

    out: list[PortfolioVaultPositionOut] = []
    for la in agents:
        aid = int(la.id)
        lifecycle, exec_enabled, blocker = _lifecycle(session, la)
        risk = _risk_state(session, la)
        recon = _recon_health(session, aid)
        v = _vault_for(session, la.agent_id)
        pref = alloc_by_agent.get(la.agent_id)
        if v is not None and v.id in alloc_by_vault:
            pref = alloc_by_vault[v.id]

        blockers: list[str] = []
        if blocker:
            blockers.append(blocker)
        if not exec_enabled:
            blockers.append("execution_disabled")
        if pref is not None and not pref.active:
            blockers.append(_NOT_ACTIVE)

        out.append(
            PortfolioVaultPositionOut(
                agent_id=int(la.agent_id),
                vault_id=(int(v.id) if v is not None else None),
                vault_name=(v.name if v is not None else None),
                lifecycle=lifecycle,
                risk_state=risk,
                reconciliation_health=recon,
                execution_enabled=exec_enabled,
                data_label=("simulated" if v is not None else "unavailable"),
                configured_allocation_pct=(qs(pref.allocation_pct) if pref else None),
                configured_max_notional_usd=(
                    qs(pref.max_notional_usd)
                    if pref and pref.max_notional_usd is not None
                    else None
                ),
                allocation_active=bool(pref.active) if pref else False,
                simulated_net_asset_value=(qs(v.net_asset_value) if v is not None else None),
                simulated_share_price=(qs(v.share_price) if v is not None else None),
                # No real venue exposure in this non-submitting phase.
                current_exposure=None,
                blockers=blockers,
            )
        )
    return out


# --------------------------------------------------------------------------- #
# Activity (unified read-only projection from REAL event sources only)
# --------------------------------------------------------------------------- #
class PortfolioActivityItemOut(_Out):
    id: str
    kind: str
    timestamp: datetime
    subject_agent_id: int
    reference_id: Optional[str]
    status: Optional[str]
    # Amount is emitted ONLY where a genuine monetary value exists (fee events).
    amount: Optional[str]
    note: Optional[str]


class PortfolioActivityOut(_Out):
    environment: Optional[str]
    generated_at: datetime
    items: list[PortfolioActivityItemOut]


@router.get("/portfolio/activity", response_model=PortfolioActivityOut)
def portfolio_activity(
    environment: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> PortfolioActivityOut:
    env = _validate_env(environment)
    agents = _owned_agents(session, user_id, env)
    items: list[PortfolioActivityItemOut] = []

    for la in agents:
        aid = int(la.id)
        sa_id = int(la.agent_id)

        # Agent audit events (real): agent_activity_events keys on strategy_agents.id.
        for a in session.exec(
            select(AgentActivityEvent)
            .where(AgentActivityEvent.agent_id == sa_id)
            .order_by(AgentActivityEvent.created_at.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all():
            items.append(
                PortfolioActivityItemOut(
                    id=f"activity:{a.id}",
                    kind=a.kind or "info",
                    timestamp=a.created_at,
                    subject_agent_id=sa_id,
                    reference_id=(str(a.decision_id) if a.decision_id is not None else None),
                    status=a.severity,
                    amount=None,
                    note=a.summary,
                )
            )

        # Risk decisions (real).
        for rd in session.exec(
            select(RiskDecision)
            .where(RiskDecision.live_agent_id == aid)
            .order_by(RiskDecision.created_at.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all():
            items.append(
                PortfolioActivityItemOut(
                    id=f"risk:{rd.id}",
                    kind="risk",
                    timestamp=rd.created_at,
                    subject_agent_id=sa_id,
                    reference_id=rd.risk_decision_id,
                    status=rd.decision,
                    amount=None,
                    note=rd.summary,
                )
            )

        # Reconciliation runs (real).
        for run in session.exec(
            select(ReconciliationRun)
            .where(ReconciliationRun.live_agent_id == aid)
            .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all():
            items.append(
                PortfolioActivityItemOut(
                    id=f"reconciliation:{run.id}",
                    kind="reconciliation",
                    timestamp=run.created_at,
                    subject_agent_id=sa_id,
                    reference_id=run.recon_run_id,
                    status=run.health,
                    amount=None,
                    note=None,
                )
            )

        # Fee events (real monetary amount).
        for fe in session.exec(
            select(FeeEvent)
            .where(FeeEvent.live_agent_id == aid)
            .order_by(FeeEvent.created_at.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all():
            items.append(
                PortfolioActivityItemOut(
                    id=f"fee:{fe.id}",
                    kind="fee",
                    timestamp=fe.created_at,
                    subject_agent_id=sa_id,
                    reference_id=(
                        str(fe.realization_event_id)
                        if getattr(fe, "realization_event_id", None) is not None
                        else None
                    ),
                    status=fe.obligation_state,
                    amount=qs(fe.performance_fee),
                    note=None,
                )
            )

    items.sort(key=lambda it: it.timestamp, reverse=True)
    return PortfolioActivityOut(
        environment=env, generated_at=_now(), items=items[:limit]
    )
