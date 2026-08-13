"""Funding-harvest decision engine — PURE, deterministic, PAPER by default.

This module holds only decision logic: it consumes :class:`FundingObservation`
values (produced by :mod:`app.trading.strategy.funding_feed`) and emits typed
records describing what it *would* do. It performs no I/O, reads no env, and
never signs or submits an order — the only outputs are pure data
(:class:`Opportunity`, :class:`ExitDecision`, :class:`PaperDecision`). The
default operating mode is therefore PAPER: an engine that emits an auditable
decision trail and nothing else.

Economics (why this is valid on this venue)
--------------------------------------------
The venue's taker and maker fees are BOTH zero, so the entire cost of a
round-trip funding-harvest position is the SPREAD, paid once on the way in
(a marketable entry crosses the book; the eventual exit crosses again, but the
entry test conservatively amortises a full spread over the minimum hold).

The core economic test is the NET hourly carry:

    net_bps_per_hour = abs(signed_rate) * 10_000  -  (spread_bps / min_hold_hours)

* ``abs(signed_rate) * 10_000`` is the gross funding earned per hour, in bps
  (``signed_rate`` is the venue's signed hourly funding fraction).
* ``spread_bps / min_hold_hours`` amortises the ONE-TIME spread cost across the
  minimum number of hours we expect to hold, converting a fixed entry cost into
  an hourly break-even hurdle.

This amortisation is only sound BECAUSE fees are zero: with non-zero fees the
per-round-trip cost would also include fees and the formula would understate the
hurdle. A position must clear ``min_net_carry_bps_per_hour`` to be entered, and
is exited once carry decays below the strictly-lower ``exit_carry_bps_per_hour``
— the gap between the two is deliberate hysteresis so a market hovering near the
threshold cannot thrash between enter and exit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_UP, Decimal

from purp_trading_core.precision import (
    quantize_buy_limit,
    quantize_sell_limit,
    quantize_size_down,
)

from app.trading.strategy.funding_feed import FundingObservation

__all__ = [
    "HarvestConfig",
    "Opportunity",
    "OpenPosition",
    "ExitDecision",
    "PaperDecision",
    "MODE_PAPER",
    "net_carry_bps_per_hour",
    "select_opportunity",
    "evaluate_position",
    "paper_enter",
    "paper_exit",
]

# This engine only ever emits decisions; PAPER is the sole and default mode.
MODE_PAPER = "PAPER"

_BPS = Decimal(10000)

# Action tags shared by the paper trail.
_ACTION_ENTER = "ENTER"
_ACTION_HOLD = "HOLD"
_ACTION_EXIT = "EXIT"


@dataclass(frozen=True, slots=True)
class HarvestConfig:
    """Tunable thresholds for the funding-harvest engine (all money is ``Decimal``).

    Defaults are the mainnet-tiny-account profile:

    * ``min_daily_volume_usd`` (50k): only harvest liquid markets — thinner books
      cannot be exited without unacceptable slippage.
    * ``max_spread_bps`` (15): reject wide books; the spread is the entire cost.
    * ``min_net_carry_bps_per_hour`` (2): the ENTRY hurdle on net hourly carry.
    * ``min_hold_hours`` (4): the horizon the one-time spread is amortised over.
    * ``exit_carry_bps_per_hour`` (1): the EXIT hurdle — strictly below the entry
      hurdle, giving hysteresis so the engine cannot thrash.
    * ``stop_loss_bps`` (300): exit if the mark-to-market loss reaches 3%.
    * ``max_notional_usd`` (25): hard cap on a single order's notional (mandate).
    * ``min_notional_usd`` (10): venue-minimum-viable order notional we target.
    * ``require_samples`` (3): minimum funding samples before a market is trusted.
    * ``cross_bps`` (10): how far past the touch a marketable entry crosses.
    """

    min_daily_volume_usd: Decimal = Decimal("50000")
    max_spread_bps: Decimal = Decimal("15")
    min_net_carry_bps_per_hour: Decimal = Decimal("2")
    min_hold_hours: Decimal = Decimal("4")
    exit_carry_bps_per_hour: Decimal = Decimal("1")
    stop_loss_bps: Decimal = Decimal("300")
    max_notional_usd: Decimal = Decimal("25")
    min_notional_usd: Decimal = Decimal("10")
    require_samples: int = 3
    cross_bps: Decimal = Decimal("10")

    def __post_init__(self) -> None:
        for name in (
            "min_daily_volume_usd",
            "max_spread_bps",
            "min_net_carry_bps_per_hour",
            "min_hold_hours",
            "exit_carry_bps_per_hour",
            "stop_loss_bps",
            "max_notional_usd",
            "min_notional_usd",
            "cross_bps",
        ):
            v = getattr(self, name)
            if isinstance(v, float) or not isinstance(v, Decimal):
                raise TypeError(f"{name} must be a Decimal, not a float")
        if not isinstance(self.require_samples, int) or isinstance(self.require_samples, bool):
            raise TypeError("require_samples must be an int")
        if self.min_hold_hours <= 0:
            raise ValueError("min_hold_hours must be > 0")
        if self.require_samples < 1:
            raise ValueError("require_samples must be >= 1")
        if self.min_notional_usd <= 0 or self.max_notional_usd <= 0:
            raise ValueError("notional bounds must be > 0")
        if self.max_notional_usd < self.min_notional_usd:
            raise ValueError("max_notional_usd must be >= min_notional_usd")
        # Hysteresis invariant: the entry hurdle must sit strictly above the exit
        # hurdle, or the engine could enter and immediately exit the same market.
        if self.min_net_carry_bps_per_hour <= self.exit_carry_bps_per_hour:
            raise ValueError(
                "min_net_carry_bps_per_hour must exceed exit_carry_bps_per_hour"
            )


@dataclass(frozen=True, slots=True)
class Opportunity:
    """A selected entry: side, marketable price, venue-precise size, net carry."""

    market_id: int
    symbol: str
    side: str  # "sell" when signed rate positive (short receives), else "buy"
    signed_rate: Decimal
    net_bps_per_hour: Decimal
    limit_price: Decimal
    quantity: Decimal
    notional: Decimal


@dataclass(frozen=True, slots=True)
class OpenPosition:
    """An open funding-harvest position, as the exit logic needs to see it."""

    market_id: int
    symbol: str
    side: str  # the side we ENTERED with ("sell" == short, "buy" == long)
    entry_price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class ExitDecision:
    """HOLD or EXIT plus the reason and the metrics behind it."""

    action: str  # "HOLD" or "EXIT"
    reason: str
    net_bps_per_hour: Decimal
    unrealised_loss_bps: Decimal

    @property
    def should_exit(self) -> bool:
        return self.action == _ACTION_EXIT


@dataclass(frozen=True, slots=True)
class PaperDecision:
    """A fully auditable record of what the engine WOULD have done (pure data)."""

    timestamp: datetime
    action: str
    market: str
    side: str
    size: Decimal
    price: Decimal
    net_bps_per_hour: Decimal
    rationale: str


def net_carry_bps_per_hour(
    signed_rate: Decimal, spread_bps: Decimal, config: HarvestConfig
) -> Decimal:
    """The core economic test: gross hourly funding minus amortised spread.

    ``abs(signed_rate) * 10_000 - spread_bps / min_hold_hours``. Valid only
    because venue fees are zero, so the whole round-trip cost is the spread,
    amortised across the minimum expected hold. See the module docstring.
    """
    gross = signed_rate.copy_abs() * _BPS
    amortised_spread = spread_bps / config.min_hold_hours
    return gross - amortised_spread


def _size_step(size_decimals: int) -> Decimal:
    return Decimal(1).scaleb(-size_decimals) if size_decimals > 0 else Decimal(1)


def _ceil_to_step(value: Decimal, size_decimals: int) -> Decimal:
    return value.quantize(_size_step(size_decimals), rounding=ROUND_UP)


def _marketable_limit(obs: FundingObservation, side: str, config: HarvestConfig) -> Decimal:
    """Cross the spread by ``cross_bps`` and quantise to the venue price tick.

    A SELL (short) drops its floor below the best bid; a BUY (long) lifts its
    ceiling above the best ask. The precision quantisers round each in the
    protective direction (sell UP toward reference, buy DOWN toward reference).
    """
    factor = config.cross_bps / _BPS
    if side == "sell":
        raw = obs.best_bid * (Decimal(1) - factor)
        return quantize_sell_limit(raw, obs)
    raw = obs.best_ask * (Decimal(1) + factor)
    return quantize_buy_limit(raw, obs)


def _size_at_min_viable(
    obs: FundingObservation, price: Decimal, config: HarvestConfig
) -> Decimal | None:
    """Venue-precise size for the minimum-viable notional, or ``None`` if it
    cannot fit under ``max_notional_usd``.

    We target the larger of our policy minimum (``min_notional_usd``) and the
    venue quote floor, quantise the base size DOWN to the size tick (the
    protective direction — never overshoot), then lift to whichever venue floor
    binds (``min_base_amount`` or ``min_quote_amount / price``) by rounding that
    floor UP to a whole size tick. The result is finally rejected if it would
    exceed the single-order notional cap.
    """
    if price <= 0:
        return None
    target_notional = max(config.min_notional_usd, obs.min_quote_amount)
    qty = quantize_size_down(target_notional / price, obs)
    floor_qty = max(obs.min_base_amount, obs.min_quote_amount / price)
    if qty < floor_qty:
        qty = _ceil_to_step(floor_qty, obs.size_decimals)
    if qty <= 0:
        return None
    if qty < obs.min_base_amount or qty * price < obs.min_quote_amount:
        return None  # cannot satisfy venue floors at this precision
    if qty * price > config.max_notional_usd:
        return None  # minimum viable order already breaches the notional cap
    return qty


def _evaluate_candidate(
    obs: FundingObservation, config: HarvestConfig
) -> Opportunity | None:
    """Apply every filter + the net-carry test; size and price a survivor."""
    if obs.status.lower() != "active":
        return None
    if obs.daily_volume_usd < config.min_daily_volume_usd:
        return None
    if obs.spread_bps > config.max_spread_bps:
        return None
    if obs.samples < config.require_samples:
        return None
    if obs.signed_hourly_rate == 0:
        return None  # no carry to harvest, and side would be undefined

    net = net_carry_bps_per_hour(obs.signed_hourly_rate, obs.spread_bps, config)
    if net < config.min_net_carry_bps_per_hour:
        return None

    side = "sell" if obs.signed_hourly_rate > 0 else "buy"
    limit_price = _marketable_limit(obs, side, config)
    if limit_price <= 0:
        return None
    quantity = _size_at_min_viable(obs, limit_price, config)
    if quantity is None:
        return None
    notional = quantity * limit_price
    # Depth gate: only trade if the touch can absorb the notional we intend.
    if obs.top_depth_usd < notional:
        return None

    return Opportunity(
        market_id=obs.market_id,
        symbol=obs.symbol,
        side=side,
        signed_rate=obs.signed_hourly_rate,
        net_bps_per_hour=net,
        limit_price=limit_price,
        quantity=quantity,
        notional=notional,
    )


def select_opportunity(
    observations: list[FundingObservation], config: HarvestConfig
) -> Opportunity | None:
    """Return the single best (highest NET carry) tradeable opportunity, or None.

    Ranks by net carry DESCENDING — deliberately not by raw funding — because a
    huge-funding market with a wide spread can net less than a modest-funding one
    with a tight spread. Ties break deterministically by symbol (ascending).
    """
    candidates = [
        opp
        for obs in observations
        if (opp := _evaluate_candidate(obs, config)) is not None
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda o: o.symbol)  # deterministic tie-break
    candidates.sort(key=lambda o: o.net_bps_per_hour, reverse=True)
    return candidates[0]


def _sign_flipped_against(side: str, signed_rate: Decimal) -> bool:
    """True when funding now pays the OTHER side of our position.

    A SELL (short) profits from a positive signed rate; a BUY (long) profits
    from a negative one. A strict sign change against us is a flip (a rate of
    exactly zero is decay, handled by the carry test, not a flip).
    """
    if side == "sell":
        return signed_rate < 0
    return signed_rate > 0


def _unrealised_loss_bps(current: OpenPosition, obs: FundingObservation) -> Decimal:
    """Mark-to-market loss in bps (0 when in profit).

    A short closes by BUYING at the best ask (loss if the ask has risen above
    entry); a long closes by SELLING at the best bid (loss if the bid has fallen
    below entry).
    """
    entry = current.entry_price
    if entry <= 0:
        return Decimal(0)
    if current.side == "sell":
        diff = obs.best_ask - entry
    else:
        diff = entry - obs.best_bid
    loss = diff / entry * _BPS
    return loss if loss > 0 else Decimal(0)


def evaluate_position(
    current: OpenPosition, observation: FundingObservation, config: HarvestConfig
) -> ExitDecision:
    """Decide HOLD or EXIT for an open position (pure, deterministic).

    Exit priority: market went inactive/illiquid, stop-loss breached, funding
    sign flipped against us, then net-carry decay below the exit hurdle. The exit
    hurdle is strictly below the entry hurdle (hysteresis), so a position sitting
    between the two is HELD — it would not be freshly entered, so it cannot
    thrash.
    """
    obs = observation
    net = net_carry_bps_per_hour(obs.signed_hourly_rate, obs.spread_bps, config)
    loss_bps = _unrealised_loss_bps(current, obs)

    if (
        obs.status.lower() != "active"
        or obs.daily_volume_usd < config.min_daily_volume_usd
        or obs.spread_bps > config.max_spread_bps
    ):
        return ExitDecision(_ACTION_EXIT, "inactive_or_illiquid", net, loss_bps)
    if loss_bps >= config.stop_loss_bps:
        return ExitDecision(_ACTION_EXIT, "stop_loss", net, loss_bps)
    if _sign_flipped_against(current.side, obs.signed_hourly_rate):
        return ExitDecision(_ACTION_EXIT, "funding_flip", net, loss_bps)
    if net < config.exit_carry_bps_per_hour:
        return ExitDecision(_ACTION_EXIT, "carry_decay", net, loss_bps)
    return ExitDecision(_ACTION_HOLD, "hold", net, loss_bps)


def _closing_side(entry_side: str) -> str:
    return "buy" if entry_side == "sell" else "sell"


def paper_enter(
    opportunity: Opportunity, *, timestamp: datetime, rationale: str = ""
) -> PaperDecision:
    """The PAPER record for an entry the engine WOULD place (never does)."""
    return PaperDecision(
        timestamp=timestamp,
        action=_ACTION_ENTER,
        market=opportunity.symbol,
        side=opportunity.side,
        size=opportunity.quantity,
        price=opportunity.limit_price,
        net_bps_per_hour=opportunity.net_bps_per_hour,
        rationale=rationale or "funding-harvest entry",
    )


def paper_exit(
    position: OpenPosition,
    decision: ExitDecision,
    *,
    price: Decimal,
    timestamp: datetime,
) -> PaperDecision:
    """The PAPER record for the close the engine WOULD place (never does)."""
    return PaperDecision(
        timestamp=timestamp,
        action=decision.action,
        market=position.symbol,
        side=_closing_side(position.side),
        size=position.quantity,
        price=price,
        net_bps_per_hour=decision.net_bps_per_hour,
        rationale=decision.reason,
    )
