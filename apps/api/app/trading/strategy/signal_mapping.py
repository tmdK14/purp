"""Map an evaluated strategy signal to a non-submitting ProposalDraft (3B).

Bridges the strategy DSL (:mod:`app.schemas.strategy_spec`) to the Phase 3A
proposal contract and the Lighter venue keys. The DSL's abstract order type
(``market``/``limit``) and portfolio direction become concrete venue
``ORDER_TYPES`` / ``TIME_IN_FORCE`` keys and a ``buy``/``sell`` side; sizing and
stops become exact ``Decimal`` values. Nothing here signs or submits.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from app.schemas.strategy_spec import Direction, StrategySpec
from app.services.strategy_compiler import Evaluation
from app.trading.execution.proposal_service import ProposalDraft
from app.trading.strategy import sizing as sizing_mod
from app.trading.strategy.run_identity import market_snapshot_id_for
from app.venues.lighter.types import MarketMeta

__all__ = ["map_evaluation_to_draft", "signal_confidence", "resolve_side_order"]

# DSL abstract order type -> (venue order_type key, venue time_in_force key).
_ORDER_TYPE_MAP = {
    "market": ("MARKET", "IMMEDIATE_OR_CANCEL"),
    "limit": ("LIMIT", "GOOD_TILL_TIME"),
}
_MAX_TTL_SECONDS = 24 * 3600
_MIN_TTL_SECONDS = 30


def signal_confidence(evaluation: Evaluation) -> Decimal:
    """A bounded [0,1] confidence from the fraction of passed conditions."""
    if not evaluation.detail:
        return Decimal(1)
    passed = sum(1 for _, ok in evaluation.detail if ok)
    total = len(evaluation.detail)
    return (Decimal(passed) / Decimal(total)).quantize(Decimal("0.0001"))


def resolve_side_order(spec: StrategySpec) -> tuple[str, str, str]:
    """Return (side, venue_order_type, venue_time_in_force) for an entry.

    Entry signals are long by default; a ``short_only`` mandate sells.
    """
    side = "sell" if spec.portfolio.direction is Direction.short_only else "buy"
    order_type, tif = _ORDER_TYPE_MAP[spec.execution.order_type]
    return side, order_type, tif


def _stop_levels(
    spec: StrategySpec, *, side: str, price: Decimal
) -> tuple[Optional[Decimal], Optional[Decimal]]:
    stops = spec.stops
    stop_price = take_profit = None
    if stops.stop_loss_pct is not None:
        pct = Decimal(str(stops.stop_loss_pct))
        stop_price = price * (Decimal(1) - pct) if side == "buy" else price * (Decimal(1) + pct)
    if stops.take_profit_pct is not None:
        pct = Decimal(str(stops.take_profit_pct))
        take_profit = price * (Decimal(1) + pct) if side == "buy" else price * (Decimal(1) - pct)
    return stop_price, take_profit


def map_evaluation_to_draft(
    *,
    live_agent_id: int,
    agent_id: int,
    strategy_version_id: int,
    environment: str,
    spec: StrategySpec,
    evaluation: Evaluation,
    market: str,
    market_id: int,
    price: Decimal,
    meta: MarketMeta,
    strategy_run_id: str,
    bar_timestamp: datetime,
    now: datetime,
    reference_equity_usd: Decimal = sizing_mod.DEFAULT_REFERENCE_EQUITY_USD,
    correlation_id: str = "",
) -> ProposalDraft:
    """Build a NON-SUBMITTING ProposalDraft from a should-enter evaluation."""
    if not isinstance(price, Decimal) or price <= 0:
        raise ValueError("price must be a positive Decimal")
    side, order_type, tif = resolve_side_order(spec)
    confidence = signal_confidence(evaluation)
    quantity = sizing_mod.compute_quantity(
        spec.sizing,
        price=price,
        meta=meta,
        reference_equity_usd=reference_equity_usd,
        confidence=confidence,
    )
    limit_price = None if order_type == "MARKET" else price
    stop_price, take_profit = _stop_levels(spec, side=side, price=price)

    ttl = max(_MIN_TTL_SECONDS, min(_MAX_TTL_SECONDS, int(spec.evaluation_interval_seconds)))
    rationale = spec.thesis.strip() if getattr(spec, "thesis", "") else "strategy entry signal"

    return ProposalDraft(
        live_agent_id=live_agent_id,
        agent_id=agent_id,
        strategy_version_id=strategy_version_id,
        environment=environment,
        market=market,
        market_id=market_id,
        side=side,
        order_type=order_type,
        time_in_force=tif,
        reduce_only=False,
        quantity=quantity,
        price=limit_price,
        stop_price=stop_price,
        take_profit_price=take_profit,
        rationale=rationale[:2000],
        confidence=confidence,
        generated_at=now,
        expires_at=now + timedelta(seconds=ttl),
        strategy_run_id=strategy_run_id,
        market_snapshot_id=market_snapshot_id_for(market_id=market_id, bar_timestamp=bar_timestamp),
        risk_decision_id=None,  # Phase 3C populates this at approval time.
        approval_mode="MANUAL",
        correlation_id=correlation_id,
    )
