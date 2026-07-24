"""Return and risk metrics derived from the share-price series.

Every price-based metric reads ``status='complete'`` NAV snapshots only, and
returns ``None`` when the window has no earlier observation -- never a
fabricated zero. Deposits and withdrawals cannot distort anything here
because the share price is flow-invariant by construction: mint and burn
happen at the exact ratio, so flows change share count, never price.

Definitions (calculation version 1):

- ``return_Xd``     = price_now / price_at_or_before(now - X) - 1
- ``all_time``      = price_now / first_complete_price - 1
- ``current_drawdown`` = price_now / running_max - 1  (<= 0)
- ``max_drawdown``  = min over the series of price / running_max_so_far - 1
- ``volatility``    = sample stdev of UTC-daily close-to-close returns,
                      annualized by sqrt(365); needs >= 2 daily returns
- ``best/worst day`` = extreme UTC-daily close-to-close returns
- ``win_rate``      = closed positions with realized_pnl > 0 / closed positions
- ``profit_factor`` = gross wins / |gross losses| (None with no losses)
- ``average/peak leverage`` = mean/max of gross_exposure / net_assets over
                      snapshots with net_assets > 0
- ``trade_count``   = filled orders
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlmodel import Session, func, select

from ..money import add, div, dsqrt, mul, q, sub
from ..models import NavSnapshot, Order, Position, Vault


CALCULATION_VERSION = 1

ZERO = q(Decimal(0))
ONE = q(Decimal(1))

# Bounded history: enough for a year of daily closes plus intraday texture.
_SERIES_LIMIT = 2000


@dataclass(frozen=True)
class VaultPerformance:
    return_24h: Decimal | None
    return_7d: Decimal | None
    return_30d: Decimal | None
    return_all_time: Decimal | None
    current_drawdown: Decimal | None
    max_drawdown: Decimal | None
    volatility: Decimal | None
    best_day: Decimal | None
    worst_day: Decimal | None
    win_rate: Decimal | None
    profit_factor: Decimal | None
    average_leverage: Decimal | None
    peak_leverage: Decimal | None
    trade_count: int
    vault_age_seconds: int
    calculation_version: int


def _series(session: Session, vault_id: int) -> list[NavSnapshot]:
    """The bounded, ascending complete-snapshot series."""
    rows = session.exec(
        select(NavSnapshot)
        .where(NavSnapshot.vault_id == vault_id, NavSnapshot.status == "complete")
        .order_by(NavSnapshot.id.desc())
        .limit(_SERIES_LIMIT)
    ).all()
    return list(reversed(rows))


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _price_at_or_before(rows: list[NavSnapshot], cutoff: datetime) -> Decimal | None:
    candidate = None
    for row in rows:
        if _as_utc(row.timestamp) <= cutoff:
            candidate = q(row.share_price)
        else:
            break
    return candidate


def _simple_return(now_price: Decimal, then_price: Decimal | None) -> Decimal | None:
    if then_price is None or then_price <= 0:
        return None
    return q(sub(div(now_price, then_price), ONE))


def daily_series(session: Session, vault_id: int, *, limit: int = 366) -> list[tuple[date, Decimal]]:
    """Last complete snapshot per UTC day, ascending, bounded by ``limit``."""
    rows = _series(session, vault_id)
    closes: dict[date, Decimal] = {}
    for row in rows:
        closes[_as_utc(row.timestamp).date()] = q(row.share_price)
    ordered = sorted(closes.items())
    return ordered[-limit:]


def _daily_returns(closes: list[tuple[date, Decimal]]) -> list[Decimal]:
    values = []
    for (_, previous), (_, current) in zip(closes, closes[1:]):
        if previous > 0:
            values.append(q(sub(div(current, previous), ONE)))
    return values


def _stdev_sample(values: list[Decimal]) -> Decimal | None:
    if len(values) < 2:
        return None
    total = ZERO
    for value in values:
        total = q(add(total, value))
    mean = q(div(total, Decimal(len(values))))
    squares = ZERO
    for value in values:
        deviation = q(sub(value, mean))
        squares = q(add(squares, q(mul(deviation, deviation))))
    variance = q(div(squares, Decimal(len(values) - 1)))
    return dsqrt(variance)


def compute_performance(
    session: Session, vault: Vault, *, now: datetime
) -> VaultPerformance:
    rows = _series(session, vault.id)

    return_24h = return_7d = return_30d = return_all_time = None
    current_drawdown = max_drawdown = None
    volatility = best_day = worst_day = None
    average_leverage = peak_leverage = None

    if rows:
        now_price = q(rows[-1].share_price)
        return_24h = _simple_return(now_price, _price_at_or_before(rows, now - timedelta(hours=24)))
        return_7d = _simple_return(now_price, _price_at_or_before(rows, now - timedelta(days=7)))
        return_30d = _simple_return(now_price, _price_at_or_before(rows, now - timedelta(days=30)))
        first_price = q(rows[0].share_price)
        return_all_time = _simple_return(now_price, first_price)

        running_max = ZERO
        worst = None
        for row in rows:
            price = q(row.share_price)
            if price > running_max:
                running_max = price
            if running_max > 0:
                drawdown = q(sub(div(price, running_max), ONE))
                if worst is None or drawdown < worst:
                    worst = drawdown
        max_drawdown = worst
        if running_max > 0:
            current_drawdown = q(sub(div(now_price, running_max), ONE))

        closes = daily_series(session, vault.id)
        day_returns = _daily_returns(closes)
        if day_returns:
            best_day = max(day_returns)
            worst_day = min(day_returns)
        deviation = _stdev_sample(day_returns)
        if deviation is not None:
            volatility = q(mul(deviation, dsqrt(Decimal(365))))

        leverage_points = []
        for row in rows:
            net = q(row.net_assets)
            if net > 0:
                leverage_points.append(q(div(q(row.gross_exposure), net)))
        if leverage_points:
            total = ZERO
            for point in leverage_points:
                total = q(add(total, point))
            average_leverage = q(div(total, Decimal(len(leverage_points))))
            peak_leverage = max(leverage_points)

    win_rate = profit_factor = None
    closed = session.exec(
        select(Position.realized_pnl).where(
            Position.vault_id == vault.id, Position.status == "closed"
        )
    ).all()
    if closed:
        wins = ZERO
        losses = ZERO
        winners = 0
        for realized in closed:
            realized = q(realized)
            if realized > 0:
                winners += 1
                wins = q(add(wins, realized))
            elif realized < 0:
                losses = q(sub(losses, realized))  # accumulate |loss|
        win_rate = q(div(Decimal(winners), Decimal(len(closed))))
        if losses > 0:
            profit_factor = q(div(wins, losses))

    trade_count = session.exec(
        select(func.count(Order.id)).where(
            Order.vault_id == vault.id, Order.status == "filled"
        )
    ).one()

    created = _as_utc(vault.created_at)
    vault_age_seconds = max(0, int((now - created).total_seconds()))

    return VaultPerformance(
        return_24h=return_24h,
        return_7d=return_7d,
        return_30d=return_30d,
        return_all_time=return_all_time,
        current_drawdown=current_drawdown,
        max_drawdown=max_drawdown,
        volatility=volatility,
        best_day=best_day,
        worst_day=worst_day,
        win_rate=win_rate,
        profit_factor=profit_factor,
        average_leverage=average_leverage,
        peak_leverage=peak_leverage,
        trade_count=int(trade_count),
        vault_age_seconds=vault_age_seconds,
        calculation_version=CALCULATION_VERSION,
    )
