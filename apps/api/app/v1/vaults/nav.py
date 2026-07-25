"""The single deterministic NAV calculation path.

No other Phase 4 code computes NAV. Calculation version 1:

    cash                 = vault.cash_balance
    position_value       = sum of open-position unrealized PnL at fresh marks
    funding_net          = sum of funding_paid over ALL positions (signed)
    receivables          = max(funding_net, 0)
    liabilities          = max(-funding_net, 0)
    accrued_trading_fees = 0    # trading fees settle into cash at fill time
    nav_pre_fee          = cash + position_value + receivables - liabilities
                           - accrued_trading_fees
    accrued_performance  = q_down(max(0, pre_fee_price - high_water_mark)
                                  * total_shares * fee_bps / 10000)
    net_asset_value      = nav_pre_fee - accrued_performance

Deducting the *accrued* fee inside NAV is what makes deposits and withdrawals
between settlements fair: an investor entering above the high-water mark pays
the embedded accrual in the price they receive, and settlement converts
accrual to a cash debit without moving the share price at all.

**Unavailable, never zero.** Every open position needs a mark no older than
``settings.v1_nav_max_mark_age_seconds`` from the shared normalized market
cache -- the same cache the risk path prices against. A stale or missing mark
flips the whole result to unavailable, naming the offending markets; every
consumer refuses via :func:`require_available` rather than substituting zero.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ...config import settings
from ...services import queries
from ..accounting import unrealized_pnl
from ..errors import ErrorCode, V1Error
from ..idempotency import _ensure_sqlite_outer_transaction
from ..money import add, div, mul, neg, q, q_down, sub
from ..models import NavSnapshot, Position, Vault
from ..observability.metrics import NAV_UNAVAILABLE_TOTAL
from ..runtime_market_data import _cached_market, _classify_freshness, _decimal
from .shares import share_price as _share_price


CALCULATION_VERSION = 1

ZERO = q(Decimal(0))

TRIGGERS = frozenset({
    "deposit", "withdrawal", "fill", "position_close", "funding",
    "interval", "day_boundary", "fee_settlement_before",
    "fee_settlement_after", "manual", "admin_manual_recalculation",
})

_SNAPSHOT_CONSTRAINT = "uq_nav_snapshot_period"
_SNAPSHOT_SQLITE_COLUMNS = (
    "nav_snapshots.vault_id",
    "nav_snapshots.trigger",
    "nav_snapshots.period_key",
)


@dataclass(frozen=True)
class NavResult:
    available: bool
    cash: Decimal
    position_value: Decimal
    receivables: Decimal
    liabilities: Decimal
    accrued_trading_fees: Decimal
    accrued_funding: Decimal
    accrued_performance_fees: Decimal
    nav_pre_fee: Decimal
    net_asset_value: Decimal
    total_shares: Decimal
    share_price: Decimal
    gross_exposure: Decimal
    missing_markets: tuple[str, ...]
    reconciliation: dict


def _mark_for(session: Session, market: str) -> tuple[Decimal | None, float | None]:
    """A fresh mark for ``market`` from the shared cache, or ``None``.

    ``None`` means absent, unpriced, of unknowable age, stale by the market
    cache's own classification, or older than the NAV freshness ceiling --
    every one of which must make NAV unavailable rather than price at a guess.
    """
    snapshot = queries.get_rows_snapshot(session)
    row = _cached_market(snapshot.rows, market)
    if row is None or row.get("price") is None:
        return None, None
    if row.get("age_seconds") is None:
        return None, None
    age, freshness = _classify_freshness(
        row, market=market, cache_age_seconds=snapshot.age_seconds
    )
    if freshness == "stale" or age > settings.v1_nav_max_mark_age_seconds:
        return None, float(age)
    price = q(Decimal(_decimal(row["price"])))
    if price <= 0:
        return None, float(age)
    return price, float(age)


def compute_nav(session: Session, vault: Vault, *, now: datetime) -> NavResult:
    """Compute NAV for ``vault`` from its rows and the shared market cache."""
    positions = session.exec(
        select(Position).where(Position.vault_id == vault.id)
    ).all()

    cash = q(vault.cash_balance)
    total_shares = q(vault.total_shares)

    position_value = ZERO
    gross_exposure = ZERO
    funding_net = ZERO
    missing: list[str] = []
    marks: dict[str, str] = {}

    for position in positions:
        funding_net = q(add(funding_net, q(position.funding_paid)))
        if position.status != "open" or q(position.quantity) == 0:
            continue
        mark, _age = _mark_for(session, position.market)
        if mark is None:
            missing.append(position.market)
            continue
        marks[position.market] = format(mark, "f")
        position_value = q(add(position_value, unrealized_pnl(position, mark)))
        gross_exposure = q(add(gross_exposure, q(mul(q(position.quantity), mark))))

    available = not missing
    receivables = funding_net if funding_net > 0 else ZERO
    liabilities = q(neg(funding_net)) if funding_net < 0 else ZERO
    accrued_trading_fees = ZERO

    nav_pre_fee = q(
        sub(
            sub(
                q(add(q(add(cash, position_value)), receivables)),
                liabilities,
            ),
            accrued_trading_fees,
        )
    )

    accrued_performance = ZERO
    if available and total_shares > 0 and vault.performance_fee_bps > 0:
        pre_fee_price = _share_price(nav_pre_fee, total_shares)
        excess = q(sub(pre_fee_price, q(vault.high_water_mark)))
        if excess > 0:
            accrued_performance = q_down(
                div(
                    mul(q(mul(excess, total_shares)), Decimal(vault.performance_fee_bps)),
                    Decimal(10000),
                )
            )

    net_asset_value = q(sub(nav_pre_fee, accrued_performance))
    price = _share_price(net_asset_value, total_shares) if available else ZERO

    reconciliation = {
        "calculation_version": CALCULATION_VERSION,
        "open_positions": sum(
            1 for p in positions if p.status == "open" and q(p.quantity) != 0
        ),
        "marks": marks,
        "max_mark_age_seconds": settings.v1_nav_max_mark_age_seconds,
        "missing_markets": sorted(missing),
        "computed_at": now.astimezone(timezone.utc).isoformat(),
    }

    if not available:
        # Components that depend on marks are meaningless; report them zeroed
        # with the reason recorded, and never let a consumer price from them.
        return NavResult(
            available=False,
            cash=cash,
            position_value=ZERO,
            receivables=receivables,
            liabilities=liabilities,
            accrued_trading_fees=ZERO,
            accrued_funding=funding_net,
            accrued_performance_fees=ZERO,
            nav_pre_fee=ZERO,
            net_asset_value=ZERO,
            total_shares=total_shares,
            share_price=ZERO,
            gross_exposure=ZERO,
            missing_markets=tuple(sorted(missing)),
            reconciliation=reconciliation,
        )

    return NavResult(
        available=True,
        cash=cash,
        position_value=position_value,
        receivables=receivables,
        liabilities=liabilities,
        accrued_trading_fees=accrued_trading_fees,
        accrued_funding=funding_net,
        accrued_performance_fees=accrued_performance,
        nav_pre_fee=nav_pre_fee,
        net_asset_value=net_asset_value,
        total_shares=total_shares,
        share_price=price,
        gross_exposure=gross_exposure,
        missing_markets=(),
        reconciliation=reconciliation,
    )


def require_available(result: NavResult) -> NavResult:
    """Refuse to let an unavailable NAV price anything."""
    if not result.available:
        NAV_UNAVAILABLE_TOTAL.inc()
        raise V1Error(
            409,
            ErrorCode.NAV_UNAVAILABLE,
            "Net asset value is unavailable; required market data is missing or stale",
            {"missing_markets": list(result.missing_markets)},
        )
    return result


def record_snapshot(
    session: Session,
    vault: Vault,
    *,
    now: datetime,
    trigger: str,
    period_key: str | None = None,
    result: NavResult | None = None,
) -> NavSnapshot:
    """Write one NAV snapshot and refresh the vault's cached observation.

    A ``period_key`` collision (the job ran twice) returns the existing row
    untouched. The vault's cached ``net_asset_value``/``share_price`` are only
    refreshed from an *available* result -- an unavailable calculation must
    never overwrite the last honest observation.
    """
    if trigger not in TRIGGERS:
        raise V1Error(409, ErrorCode.VALIDATION_ERROR, f"Unknown NAV trigger {trigger!r}")

    if period_key is not None:
        existing = session.exec(
            select(NavSnapshot).where(
                NavSnapshot.vault_id == vault.id,
                NavSnapshot.trigger == trigger,
                NavSnapshot.period_key == period_key,
            )
        ).first()
        if existing is not None:
            return existing

    if result is None:
        result = compute_nav(session, vault, now=now)

    drawdown = ZERO
    hwm = q(vault.high_water_mark)
    if result.available and hwm > 0 and result.share_price < hwm:
        drawdown = q(div(sub(hwm, result.share_price), hwm))

    row = NavSnapshot(
        vault_id=vault.id,
        timestamp=now,
        trigger=trigger,
        period_key=period_key,
        status="complete" if result.available else "unavailable",
        calculation_version=CALCULATION_VERSION,
        cash_balance=result.cash,
        position_value=result.position_value,
        receivables=result.receivables,
        liabilities=result.liabilities,
        accrued_trading_fees=result.accrued_trading_fees,
        accrued_funding=result.accrued_funding,
        accrued_performance_fees=result.accrued_performance_fees,
        unrealized_pnl=result.position_value,
        realized_pnl=ZERO,
        accrued_fees=result.accrued_performance_fees,
        gross_assets=result.nav_pre_fee,
        gross_exposure=result.gross_exposure,
        net_assets=result.net_asset_value,
        total_shares=result.total_shares,
        share_price=result.share_price,
        high_water_mark=hwm,
        drawdown_pct=drawdown,
        reconciliation=result.reconciliation,
    )

    if period_key is None:
        session.add(row)
        session.flush()
    else:
        _ensure_sqlite_outer_transaction(session)
        nested = session.begin_nested()
        session.add(row)
        try:
            session.flush()
            nested.commit()
        except IntegrityError as error:
            nested.rollback()
            from ..idempotency import is_expected_unique_violation

            if not is_expected_unique_violation(
                error,
                constraint=_SNAPSHOT_CONSTRAINT,
                sqlite_columns=_SNAPSHOT_SQLITE_COLUMNS,
            ):
                raise
            return session.exec(
                select(NavSnapshot).where(
                    NavSnapshot.vault_id == vault.id,
                    NavSnapshot.trigger == trigger,
                    NavSnapshot.period_key == period_key,
                )
            ).one()

    if result.available:
        vault.net_asset_value = result.net_asset_value
        vault.gross_asset_value = result.nav_pre_fee
        vault.share_price = result.share_price
        vault.updated_at = datetime.now(timezone.utc)
        session.add(vault)

    return row
