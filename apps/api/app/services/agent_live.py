"""The guarded live venue bridge (§21 Phases 7–8).

This is the module where a strategy an AI designed becomes an order that spends
real money, so it is written to be boring and to refuse by default.

**Shadow mode is the point.** A deployment in `shadow` runs the entire live path
— readiness gates, sizing, account limits, intent construction — and then stops
immediately before submission, recording exactly what it would have sent. That
turns "does the bridge work" into a question answerable from data rather than
from hope, and §21 requires it before Hyperliquid (Phase 7) and again before
Lighter (Phase 8).

**Five independent gates** stand between a paper agent and a filled order:

1. `agent_live_trading_enabled` — a flag distinct from `execution_enabled`, so a
   venue key existing is not by itself permission for an agent to use it.
2. A beta allowlist that denies when unset. Forgetting to configure it cannot be
   what puts an agent into production.
3. A connected, active, non-kill-switched venue account.
4. A venue on `agent_live_venues`.
5. A shadow record of at least `agent_shadow_min_decisions` decisions.

They are separate because they fail differently. A flag can be flipped by
mistake; an allowlist cannot silently include everyone; a shadow history cannot
be faked by configuration at all. Any one of them refusing is a refusal.

**What this module does not do:** it does not compute signals, size positions, or
decide anything. The decision arrived already made and already risk-checked by
`agent_risk`, which never sees a model output or a peer message. This module only
asks "may this go out, and did it land."
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, select

from ..config import settings
from ..models import (
    AgentDecision, AgentDeployment, AgentTradingAccount, ExecutionIntent, Market,
    PositionReconciliation, StrategyAgent, utcnow,
)
from . import execution

# A deployment mode. `shadow` is a first-class mode rather than a flag on `live`
# so that a shadow deployment can never be one boolean away from submitting.
MODES = ("paper", "shadow", "live")

# Intent status meaning "constructed and checked, deliberately not sent". Kept
# distinct from `blocked_execution_disabled`, which means something refused it —
# a shadow intent was never going to be sent, and conflating the two would make
# the shadow record useless as evidence that the path works.
SHADOW_STATUS = "shadow"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _allowlist() -> set[str]:
    return {
        entry.strip().lower()
        for entry in (settings.agent_live_beta_addresses or "").split(",")
        if entry.strip()
    }


def _live_venues() -> set[str]:
    return {
        entry.strip().lower()
        for entry in (settings.agent_live_venues or "").split(",")
        if entry.strip()
    }


@dataclass
class Readiness:
    """Whether a deployment may send a live order, and why not if it may not.

    `blockers` is ordered most-fundamental-first, matching `agent_risk`, so the
    first line a user reads is the one that actually matters rather than an
    incidental detail.
    """

    allowed: bool
    blockers: list[str] = field(default_factory=list)
    shadow_decisions: int = 0
    shadow_required: int = 0

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "blockers": list(self.blockers),
            "shadow_decisions": self.shadow_decisions,
            "shadow_required": self.shadow_required,
        }


def count_shadow_decisions(session: Session, deployment: AgentDeployment) -> int:
    """How many shadow intents this *agent* has produced.

    Counts intents rather than decisions: a decision that never reached the
    bridge proves nothing about the bridge. This is the one gate that cannot be
    satisfied by changing configuration.

    Scoped to the agent rather than the deployment on purpose. Going live means
    creating a *new* deployment, which would start with an empty shadow history
    if this were per-deployment — making the gate permanently unsatisfiable. The
    claim being validated is "this agent's strategy has run the live path", and
    that survives the deployment it was proven on.
    """
    rows = session.exec(
        select(ExecutionIntent.id)
        .where(ExecutionIntent.status == SHADOW_STATUS)
        .where(ExecutionIntent.plan_id == _shadow_plan_id(deployment))
    ).all()
    return len(rows)


def _shadow_plan_id(deployment: AgentDeployment) -> str:
    """Tag shadow intents with their agent so they can be counted.

    `ExecutionIntent` has no agent column — it predates the Launchpad — and
    adding one would touch the live execution table for the sake of a counter.
    `plan_id` is already a free-form provenance string, so it carries this.
    """
    return f"agent-shadow:{deployment.agent_id}"


def evaluate_readiness(
    session: Session, deployment: AgentDeployment, agent: Optional[StrategyAgent] = None
) -> Readiness:
    """Answer whether this deployment may trade live. Refuses by default."""
    blockers: list[str] = []

    if not settings.agent_live_trading_enabled:
        blockers.append("live agent trading is disabled for this deployment")

    owner = (deployment.owner_address or "").lower()
    allowed_owners = _allowlist()
    if not allowed_owners:
        blockers.append("the live beta allowlist is empty, so nobody is admitted")
    elif owner not in allowed_owners:
        blockers.append("this owner is not on the live beta allowlist")

    account: Optional[AgentTradingAccount] = None
    if deployment.trading_account_id is None:
        blockers.append("no venue account is connected to this deployment")
    else:
        account = session.get(AgentTradingAccount, deployment.trading_account_id)
        if account is None:
            blockers.append("the connected venue account no longer exists")
        else:
            if account.owner_address.lower() != owner:
                # Belt and braces: a deployment must not be able to trade through
                # an account belonging to somebody else.
                blockers.append("the venue account belongs to a different owner")
            if account.status != "active":
                blockers.append(f"the venue account is {account.status}")
            if account.kill_switch:
                blockers.append("the venue account kill switch is engaged")
            if account.venue_slug.lower() not in _live_venues():
                blockers.append(
                    f"{account.venue_slug} is not enabled for live agent trading"
                )

    shadow_seen = count_shadow_decisions(session, deployment)
    shadow_required = max(0, settings.agent_shadow_min_decisions)
    if shadow_seen < shadow_required:
        blockers.append(
            f"shadow validation incomplete: {shadow_seen} of {shadow_required} decisions"
        )

    blockers.extend(_reconciliation_blockers(session, deployment))

    return Readiness(
        allowed=not blockers,
        blockers=blockers,
        shadow_decisions=shadow_seen,
        shadow_required=shadow_required,
    )


def _reconciliation_blockers(
    session: Session, deployment: AgentDeployment
) -> list[str]:
    """Refuse to trade live without a recent venue position comparison.

    `detect_drift` returns an empty list both when the venue agrees with us and
    when no reconciliation has ever run. Those are opposite situations and this
    is what keeps them from being treated alike: an agent must not send orders
    against a picture nothing has verified.

    It matters most for the venues where reconciliation is weakest. Hyperliquid
    reconciliation is operator-triggered rather than scheduled, so it goes stale
    on its own; Lighter has no reconciliation path at all, so this gate is what
    stops `agent_live_venues=lighter` from quietly enabling unguarded live
    trading before Phase 8 is genuinely finished.
    """
    max_age = settings.agent_live_max_reconciliation_age_seconds
    if max_age <= 0 or deployment.trading_account_id is None:
        return []

    latest = session.exec(
        select(PositionReconciliation)
        .where(PositionReconciliation.account_id == deployment.trading_account_id)
        .order_by(PositionReconciliation.timestamp.desc())
    ).first()
    if latest is None:
        return [
            "no venue reconciliation has ever run for this account, so its "
            "positions are unverified"
        ]

    age = (utcnow() - _aware(latest.timestamp)).total_seconds()
    if age > max_age:
        return [
            f"the last venue reconciliation is {age / 60:.0f} minutes old "
            f"(limit {max_age / 60:.0f})"
        ]
    return []


def _resolve_market_row(session: Session, symbol: str, venue_slug: str) -> Optional[dict]:
    """Build the market row `execution.build_agent_plan` expects."""
    market = session.exec(
        select(Market).where(Market.symbol == f"{symbol}-USD")
    ).first()
    if market is None:
        return None
    return {
        "market_id": str(market.id),
        "base_asset": market.base_asset or symbol,
        "venue_slug": venue_slug,
    }


def _policy_for(
    decision: AgentDecision,
    account: AgentTradingAccount,
    notional_usd: float,
    *,
    reduce_only: bool,
) -> dict:
    """Build the full policy `build_agent_plan` requires.

    Every key is mandatory there; passing a partial dict raises `KeyError` before
    anything reaches a venue, which is how the live path stayed broken while the
    shadow tests passed — shadow never calls this.

    `side` is the *order's* direction, so an exit inverts: closing a long is a
    short-side order. Sizing is pinned to the caller's already-risk-checked
    notional by setting `max_position_pct` and `risk_budget_pct` wide enough not
    to bind — `agent_risk` sized this order, and re-sizing it here would silently
    disagree with the position Purp has recorded.

    Exits additionally relax the entry-shaped quality gates. Refusing to close a
    position because execution quality is poor or data is briefly stale would
    trap the agent in exactly the situation those gates exist to avoid, and
    mirrors how `agent_risk` already treats exits as permissive.
    """
    equity = max(notional_usd, 1.0)
    return {
        "side": "long" if order_side_for(decision) == "buy" else "short",
        "account_equity_usd": equity,
        "signal_confidence": 1.0,
        "requested_leverage": 1.0,
        "max_leverage": max(1.0, account.max_leverage),
        # Wide enough that the caller's notional is the binding constraint.
        "max_position_pct": 1.0,
        "risk_budget_pct": 0.25,
        "stop_distance_pct": 1.0,
        "holding_hours": 8.0,
        "max_slippage_bps": 10_000.0 if reduce_only else 30.0,
        "max_abs_annualized_funding": 1.0,
        "min_execution_score": 0.0 if reduce_only else 40.0,
        "require_fresh": not reduce_only,
        "reject_low_confidence": not reduce_only,
    }


@dataclass
class BridgeResult:
    """What the bridge did with one approved decision."""

    mode: str
    submitted: bool
    intent_id: Optional[int] = None
    status: str = ""
    reason: str = ""


def _intent_key(deployment: AgentDeployment, decision: AgentDecision) -> str:
    """Idempotency key for one decision's order.

    Keyed on the decision, not the clock: a retry after a crash must reuse the
    same key so the venue sees one order. Duplicating a live order is the failure
    this whole module exists to avoid.
    """
    return f"agent:{deployment.id}:decision:{decision.id}"


def order_side_for(decision: AgentDecision) -> str:
    """Map a decision onto the side its venue order must carry.

    Exits invert. `decision.side` names the position, not the order: closing a
    long means *selling*. Deriving the order side straight from `decision.side`
    — as an earlier version did — turned every exit into a second entry in the
    same direction, doubling the position instead of closing it.

        entry + long  → buy      exit + long  → sell
        entry + short → sell     exit + short → buy
    """
    opening = decision.proposed_action != "exit"
    if decision.side == "long":
        return "buy" if opening else "sell"
    return "sell" if opening else "buy"


def bridge_decision(
    session: Session,
    deployment: AgentDeployment,
    decision: AgentDecision,
    *,
    reduce_only: Optional[bool] = None,
    executor=None,
) -> BridgeResult:
    """Take an already-approved decision to the venue, or record what would go.

    Paper deployments never reach here. Shadow deployments construct a complete
    intent and stop. Live deployments submit only if every readiness gate passes
    *at this moment* — re-checked per order rather than once at deploy, because a
    kill switch flipped five minutes ago must stop the next order.

    `reduce_only` defaults from the decision: an exit is always reduce-only, so
    a venue that has already been flattened by a liquidation cannot have a fresh
    position opened by our close order. Callers may override, but should not
    need to.
    """
    if reduce_only is None:
        reduce_only = decision.proposed_action == "exit"
    if deployment.mode == "paper":
        return BridgeResult(mode="paper", submitted=False, reason="paper deployment")

    if deployment.trading_account_id is None:
        return BridgeResult(
            mode=deployment.mode, submitted=False,
            reason="no venue account is connected to this deployment",
        )
    account = session.get(AgentTradingAccount, deployment.trading_account_id)
    if account is None:
        return BridgeResult(
            mode=deployment.mode, submitted=False,
            reason="the connected venue account no longer exists",
        )

    row = _resolve_market_row(session, decision.symbol, account.venue_slug)
    if row is None:
        return BridgeResult(
            mode=deployment.mode, submitted=False,
            reason=f"no market record for {decision.symbol}",
        )

    size_usd = decision.final_size_usd or decision.proposed_size_usd
    # An agent-originated order is capped independently of the account's own
    # limit. Narrowing rather than rejecting, matching how `agent_risk` treats
    # sizing: a constrained order should still trade, at a permitted size.
    #
    # Exits are deliberately NOT capped. Capping a close would leave a residual
    # live position that Purp's books show as flat — the exact divergence this
    # module exists to prevent. The cap limits how much risk an agent may take
    # on, never how much it may shed.
    capped = size_usd if reduce_only else min(size_usd, settings.agent_live_max_order_usd)

    key = _intent_key(deployment, decision)

    if deployment.mode == "shadow":
        return _record_shadow(
            session, deployment, decision, account, row, capped, key,
            reduce_only=reduce_only,
        )

    readiness = evaluate_readiness(session, deployment)
    if not readiness.allowed:
        return BridgeResult(
            mode="live", submitted=False, status="blocked",
            reason=readiness.blockers[0],
        )

    intent = execution.create_execution_intent(
        session, account=account, idempotency_key=key, row=row,
        policy=_policy_for(decision, account, capped, reduce_only=reduce_only),
        reduce_only=reduce_only, executor=executor,
    )
    decision.execution_intent_id = intent.id
    session.add(decision)
    session.commit()
    return BridgeResult(
        mode="live", submitted=intent.status == "submitted",
        intent_id=intent.id, status=intent.status, reason=intent.error,
    )


def _record_shadow(
    session: Session,
    deployment: AgentDeployment,
    decision: AgentDecision,
    account: AgentTradingAccount,
    row: dict,
    size_usd: float,
    key: str,
    *,
    reduce_only: bool = False,
) -> BridgeResult:
    """Write what a live order would have been, without sending it.

    Reuses `ExecutionIntent` so the shadow record has exactly the shape the real
    one will have. A shadow that stored a different structure would validate a
    path nobody is going to run.
    """
    existing = session.exec(
        select(ExecutionIntent)
        .where(ExecutionIntent.account_id == account.id)
        .where(ExecutionIntent.idempotency_key == key)
    ).first()
    if existing is not None:
        return BridgeResult(
            mode="shadow", submitted=False, intent_id=existing.id,
            status=existing.status, reason="already recorded",
        )

    intent = ExecutionIntent(
        account_id=account.id,
        idempotency_key=key,
        plan_id=_shadow_plan_id(deployment),
        market_id=row["market_id"],
        coin=row["base_asset"],
        side=order_side_for(decision),
        notional_usd=round(size_usd, 2),
        limit_price=decision.price,
        leverage=1.0,
        reduce_only=reduce_only,
        status=SHADOW_STATUS,
        response_json=json.dumps({
            "shadow": True,
            "decision_id": decision.id,
            "deployment_id": deployment.id,
            "action": decision.proposed_action,
            "would_have_sent": {
                "coin": row["base_asset"],
                "side": order_side_for(decision),
                "notional_usd": round(size_usd, 2),
                "reduce_only": reduce_only,
                "reference_price": decision.price,
            },
        }, separators=(",", ":"), default=str),
    )
    session.add(intent)
    session.commit()
    session.refresh(intent)

    decision.execution_intent_id = intent.id
    session.add(decision)
    session.commit()
    return BridgeResult(
        mode="shadow", submitted=False, intent_id=intent.id, status=SHADOW_STATUS,
        reason="recorded without sending",
    )


# ---- Reconciliation ---------------------------------------------------------


@dataclass
class Drift:
    """A disagreement between what we intended and what the venue holds."""

    coin: str
    intended_usd: float
    venue_usd: float

    @property
    def delta_usd(self) -> float:
        return self.venue_usd - self.intended_usd


def detect_drift(
    session: Session, deployment: AgentDeployment, *, tolerance_usd: float = 25.0
) -> list[Drift]:
    """Compare intended exposure against the venue's last reconciliation.

    Drift is the failure mode that matters most in live trading: a position the
    venue holds and we do not know about will not be closed by our exit rules,
    because those rules only look at positions we recorded. Detecting it is what
    lets the runtime halt instead of trading on a false picture.

    Returns an empty list when there is nothing to compare against — silence
    here means "no evidence of drift", never "verified in agreement", and the
    caller must not treat the two as the same.
    """
    if deployment.trading_account_id is None:
        return []
    latest = session.exec(
        select(PositionReconciliation)
        .where(PositionReconciliation.account_id == deployment.trading_account_id)
        .order_by(PositionReconciliation.timestamp.desc())
    ).first()
    if latest is None:
        return []

    # Both venue collectors emit the same position shape — {coin, signed_size,
    # notional_usd, ...} under details_json["positions"] — which is why this one
    # reconciliation path covers Hyperliquid (Phase 7) and Lighter (Phase 8)
    # without branching on venue.
    try:
        details = json.loads(latest.details_json or "{}")
    except (TypeError, ValueError):
        return []
    venue_positions = details.get("positions") if isinstance(details, dict) else None
    if not isinstance(venue_positions, list):
        return []

    from .agent_runtime import load_portfolio

    intended = load_portfolio(session, deployment).open_positions
    drifts: list[Drift] = []
    seen: set[str] = set()

    for entry in venue_positions:
        if not isinstance(entry, dict):
            continue
        coin = str(entry.get("coin") or entry.get("symbol") or "").upper()
        if not coin:
            continue
        seen.add(coin)
        venue_usd = float(entry.get("notional_usd") or entry.get("position_value") or 0.0)
        intended_usd = float(intended.get(coin, 0.0))
        if abs(venue_usd - abs(intended_usd)) > tolerance_usd:
            drifts.append(Drift(coin=coin, intended_usd=intended_usd, venue_usd=venue_usd))

    # A position we think we hold that the venue does not report is drift too,
    # and the more dangerous direction: our exit rules would target something
    # that is not there.
    for coin, intended_usd in intended.items():
        if coin not in seen and abs(intended_usd) > tolerance_usd:
            drifts.append(Drift(coin=coin, intended_usd=intended_usd, venue_usd=0.0))

    return drifts
