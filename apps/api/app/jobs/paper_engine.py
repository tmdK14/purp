"""The paper-engine background jobs.

A paper vault is a live product, not a rehearsal: between one trade intent and
the next its open positions must keep marking, its resting limit orders must
fill when the market crosses them, funding must accrue, and stale orders must
expire -- all without a runtime call. These jobs do that work off a timer, and
every one of them is written so that running it twice, on two workers, or after
a crash mid-cycle is indistinguishable from running it once.

That idempotency is not decoration; it is the whole design constraint. A market
data snapshot is read from the shared normalized cache
(``queries.get_rows_snapshot``) and never from an upstream provider, so a fill
is a pure function of the row that priced it. Every fill's identity
(``venue_fill_id``) is derived deterministically from the order and the
evaluation window, so the order store's per-``venue_fill_id`` deduplication
turns a re-run into a no-op rather than a double fill. Funding keys on the
unique ``(position_id, period_key)`` index, so a second pass in the same hour
inserts nothing and applies nothing. Expiry only ever moves a non-terminal row.

The one asymmetry worth stating out loud: the paper adapter settles every fill
unconditionally inside its own transaction, but this JOB path must not. A fill
recorded here settles into a position and vault cash *only when*
``record_fill`` actually returned a new ``Fill`` -- a replayed window returns
``None``, and settling on ``None`` is exactly the double-settle a crash-and-rerun
would cause. Shadow orders are never settled at all: they write orders and fills
and nothing that feeds a public performance number.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..services import queries
from ..v1 import events
from ..v1.accounting import (
    apply_delta,
    apply_fill,
    apply_funding,
    assert_invariants,
    mark_to_market,
)
from ..v1.execution.model import BookQuote, price_limit_order, synthesize_book
from ..v1.execution.paper import fill_direction
from ..v1.models import (
    Fill,
    Order,
    Position,
    PositionFundingAccrual,
    TradeIntent,
    Vault,
    VaultTransaction,
)
from ..v1.money import add, div, mul, neg, parse_money, q
from ..v1.orders import TERMINAL_STATUSES, record_fill, transition
from ..v1.vaults.nav import record_snapshot as record_nav_snapshot
from ..v1.runtime_auth import RuntimePrincipal
from ..v1.runtime_market_data import (
    _cached_market,
    _classify_freshness,
    _decimal,
    _fresh_quotes,
)


ZERO = q(Decimal(0))

# The perpetual funding interval the documented model normalizes to (see
# ``docs/v1/execution-model.md`` §8). One accrual is written per position per
# funding *hour*, and a funding hour is one eighth of this window's charge.
FUNDING_INTERVAL_HOURS = Decimal(8)
FUNDING_ELAPSED_HOURS = Decimal(1)

# The statuses a resting order may hold. A fill drives the order forward along
# its own ladder; these are the two states the evaluator is allowed to advance.
_RESTING_STATUSES = ("submitted", "partially_filled")

# The request id stamped on every event the jobs emit, so a dashboard can tell a
# background fill from a runtime-driven one.
_JOB_REQUEST_ID = "paper-engine"


# --- market data ----------------------------------------------------------


@dataclass(frozen=True)
class _MarketView:
    """A fresh book for one market plus the raw funding rate behind it."""

    book: BookQuote
    stale: bool
    funding_rate: Decimal | None


def _market_view(session: Session, market: str) -> _MarketView | None:
    """Build a :class:`_MarketView` for ``market`` from the shared cache, or None.

    Reuses the runtime market-data classification helpers so the jobs and the
    risk path agree on what "stale" means for the same cache row (see
    ``risk/context._market_book``, which builds its ``BookQuote`` the same way).
    ``None`` means the market is absent from the cache or carries no usable mark
    -- there is no book to price against, so the caller skips it. Staleness is
    reported on the view, not raised: a stale book still prices, and each job
    decides whether to act on it.
    """
    snapshot = queries.get_rows_snapshot(session)
    row = _cached_market(snapshot.rows, market)
    if row is None or row.get("price") is None:
        return None

    if row.get("age_seconds") is None:
        stale = True
    else:
        _age, freshness = _classify_freshness(
            row, market=market, cache_age_seconds=snapshot.age_seconds
        )
        stale = freshness == "stale"

    bid_str, ask_str, _spread = _fresh_quotes(row, cache_age_seconds=snapshot.age_seconds)
    bid = parse_money(bid_str) if bid_str is not None else None
    ask = parse_money(ask_str) if ask_str is not None else None
    mark = parse_money(_decimal(row.get("price")))
    volume_raw = row.get("volume_24h")
    volume = parse_money(_decimal(volume_raw)) if volume_raw is not None else ZERO

    book = synthesize_book(mark, bid, ask, volume)
    funding_raw = row.get("funding_rate")
    funding_rate = parse_money(_decimal(funding_raw)) if funding_raw is not None else None
    return _MarketView(book=book, stale=stale, funding_rate=funding_rate)


def _hour_key(now: datetime) -> str:
    """The ISO timestamp of the funding/evaluation hour ``now`` falls in.

    Truncating to the hour is what makes both the funding ``period_key`` and the
    fill ``venue_fill_id`` stable across a crash-and-rerun inside the same hour:
    the same order evaluated twice in one hour derives the same identity and
    deduplicates, while the next hour is a genuinely new window.
    """
    anchored = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return anchored.isoformat()


def _job_principal(*, agent_id: int, deployment_id: int) -> RuntimePrincipal:
    """A minimal principal for the event emitters on the job path.

    The emitters read only ``agent_id``, ``deployment_id`` and ``credential_id``
    off the principal; the rest is filled with inert defaults. ``credential_id``
    is ``None`` because no API key drove the job -- the timer did.
    """
    return RuntimePrincipal(
        credential_id=None,
        key_prefix="",
        agent_id=agent_id,
        deployment_id=deployment_id,
        environment="paper",
        scopes=frozenset(),
        agent_version_id=0,
        agent_version_number=0,
        protocol_version="",
        sdk_version="",
        runtime_version="",
    )


def _open_positions(session: Session) -> list[Position]:
    return list(
        session.exec(
            select(Position)
            .where(Position.status == "open")
            .order_by(Position.id)
        )
    )


def _position_row(session: Session, vault_id: int, market: str) -> Position | None:
    return session.exec(
        select(Position).where(Position.vault_id == vault_id, Position.market == market)
    ).one_or_none()


def _latest_deployment_id(session: Session, agent_id: int) -> int | None:
    from ..models import AgentDeployment  # local import: top-level models are heavy

    return session.exec(
        select(AgentDeployment.id)
        .where(AgentDeployment.agent_id == agent_id)
        .order_by(AgentDeployment.id.desc())
        .limit(1)
    ).first()


# --- mark prices ----------------------------------------------------------


def update_mark_prices(session: Session, *, now: datetime) -> int:
    """Re-mark every open position from a fresh cache row. Returns positions moved.

    A position whose market is stale or absent from the cache is skipped -- a
    mark from a stale book is a fabricated number -- and skipped positions do
    not count. The write is gated on an *actual* mark change: if the cached mark
    already equals the stored one, nothing is written and no event is emitted,
    which is what makes a second pass over an unchanged market a no-op. The
    ``updated_at`` stamp is set from the passed ``now`` rather than a wall-clock
    read so two passes with the same clock produce byte-identical rows.
    """
    changed = 0
    views: dict[str, _MarketView | None] = {}
    for position in _open_positions(session):
        if position.market not in views:
            views[position.market] = _market_view(session, position.market)
        view = views[position.market]
        if view is None or view.stale:
            continue
        new_mark = q(view.book.mark)
        if q(position.mark_price) == new_mark:
            continue

        mark_to_market(position, new_mark)
        position.updated_at = now
        session.add(position)

        deployment_id = _latest_deployment_id(session, position.agent_id)
        if deployment_id is not None:
            events.emit_position_event(
                session,
                _job_principal(agent_id=position.agent_id, deployment_id=deployment_id),
                position,
                request_id=_JOB_REQUEST_ID,
                kind="changed",
            )
        changed += 1

    session.flush()
    return changed


# --- limit-order evaluation -----------------------------------------------


def _resting_limit_orders(session: Session) -> list[Order]:
    """The non-terminal resting limit orders, locked for update on PostgreSQL.

    ``FOR UPDATE SKIP LOCKED`` lets several workers share the evaluation without
    two of them pricing the same order: each takes a disjoint set of row locks
    and skips whatever a peer already holds. SQLite has a single writer, so the
    lock is unnecessary there and a plain SELECT is correct -- the fallback the
    brief documents.
    """
    statement = (
        select(Order)
        .where(
            Order.order_type == "limit",
            # Only gtc rests. The adapter already retires ioc/fok terminally,
            # but the query must not depend on that being true forever.
            Order.time_in_force == "gtc",
            Order.status.in_(_RESTING_STATUSES),
        )
        .order_by(Order.id)
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    return list(session.exec(statement))


def _settle_job_fill(
    session: Session,
    vault: Vault,
    order: Order,
    *,
    direction: str,
    fill_quantity: Decimal,
    fill_price: Decimal,
    fee: Decimal,
    mark: Decimal,
) -> Position:
    """Apply a settled fill to the vault's position and simulated collateral.

    Mirrors the paper adapter's ``_settle`` exactly -- weighted-average entry on
    an increase, pro-rata realization on a reduce, cash moved by the fill's
    realized PnL (already net of the fee) -- because a fill that lands on the job
    must produce the identical row a fill that landed on the adapter would.
    Called only when ``record_fill`` returned a real ``Fill`` for a *paper*
    order, which is what keeps the job from double-settling a replay or settling
    a shadow fill.
    """
    position = _position_row(session, vault.id, order.market)
    delta = apply_fill(
        position,
        side=direction,
        quantity=fill_quantity,
        price=fill_price,
        fee=fee,
    )
    if position is None:
        position = Position(
            vault_id=vault.id,
            agent_id=order.agent_id,
            market=order.market,
            side=direction,
        )
    apply_delta(position, delta, mark_price=mark)
    assert_invariants(position)
    session.add(position)

    vault.cash_balance = q(add(q(vault.cash_balance), delta.realized_pnl))
    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)
    session.flush()

    record_nav_snapshot(
        session,
        vault,
        now=datetime.now(timezone.utc),
        trigger="position_close" if delta.closed else "fill",
    )
    return position


def evaluate_pending_limit_orders(session: Session, *, now: datetime) -> int:
    """Fill resting limit orders whose market has crossed. Returns orders filled.

    Each order is priced by the documented model against a fresh cache book; a
    market that is stale, absent, or simply has not crossed leaves the order
    resting. A crossing order records a fill under a deterministic
    ``venue_fill_id`` (``job:<order_id>:<hour>``): a re-run in the same hour
    deduplicates in ``record_fill`` and returns ``None``, so the fill settles and
    the event fires exactly once even if the job crashed and restarted. Paper
    fills settle into a position and vault cash; shadow fills are recorded and
    left there, touching no money.
    """
    hour = _hour_key(now)
    sequence = int(now.astimezone(timezone.utc).timestamp() // 3600)
    filled = 0
    views: dict[str, _MarketView | None] = {}

    for order in _resting_limit_orders(session):
        if order.limit_price is None:
            continue
        if order.market not in views:
            views[order.market] = _market_view(session, order.market)
        view = views[order.market]
        if view is None or view.stale:
            continue

        direction = fill_direction(order.action, order.side)
        is_buy = direction == "long"
        remaining = q(order.remaining_quantity)
        if remaining <= 0:
            continue
        quote = price_limit_order(
            view.book, is_buy=is_buy, quantity=remaining, limit_price=q(order.limit_price)
        )
        if quote is None or q(quote.fillable_quantity) <= 0:
            continue

        recorded = record_fill(
            session,
            order,
            venue_fill_id=f"job:{order.id}:{hour}",
            quantity=quote.fillable_quantity,
            price=quote.fill_price,
            fee=quote.fee,
            is_maker=quote.is_maker,
            filled_at=now,
            sequence=sequence,
        )
        # A replayed window deduplicates to ``None``: the fill already settled on
        # the run that first recorded it, and settling again would double-count.
        if recorded is None:
            continue

        if order.execution_mode == "paper":
            vault = session.get(Vault, order.vault_id)
            _settle_job_fill(
                session,
                vault,
                order,
                direction=direction,
                fill_quantity=quote.fillable_quantity,
                fill_price=quote.fill_price,
                fee=quote.fee,
                mark=view.book.mark,
            )

        _emit_job_fill(session, order)
        filled += 1

    session.flush()
    return filled


def _emit_job_fill(session: Session, order: Order) -> None:
    """Emit ``runtime.order.fill`` / ``partial_fill`` for a fill applied on the job."""
    intent = session.get(TradeIntent, order.trade_intent_id)
    if intent is None:
        return
    principal = _job_principal(agent_id=order.agent_id, deployment_id=intent.deployment_id)
    events.emit_order_fill(
        session,
        principal,
        order,
        request_id=_JOB_REQUEST_ID,
        partial=order.status == "partially_filled",
    )


# --- funding --------------------------------------------------------------


def accrue_funding(session: Session, *, now: datetime) -> int:
    """Charge one funding accrual per open position per funding hour.

    The amount is ``rate * notional * elapsed / 8`` (see the execution-model
    doc), signed against the position side: a long pays a positive rate, a short
    receives it. The ``(position_id, period_key)`` unique index is the whole
    idempotency mechanism -- the row is inserted inside a savepoint and an
    ``IntegrityError`` from a racing worker (or a second run in the same hour) is
    swallowed, and *only a successful insert* applies the charge to the position.
    That coupling is what guarantees the funding lands on the position exactly
    once, never zero times and never twice.
    """
    hour = _hour_key(now)
    accrued = 0
    touched_vaults: set[int] = set()

    for position in _open_positions(session):
        view = _market_view(session, position.market)
        if view is None or view.funding_rate is None:
            continue

        period_key = f"{position.market}:{hour}"
        already = session.exec(
            select(PositionFundingAccrual.id).where(
                PositionFundingAccrual.position_id == position.id,
                PositionFundingAccrual.period_key == period_key,
            )
        ).first()
        if already is not None:
            continue

        notional = q(position.notional)
        magnitude = q(
            div(
                mul(mul(view.funding_rate, notional), FUNDING_ELAPSED_HOURS),
                FUNDING_INTERVAL_HOURS,
            )
        )
        amount = q(neg(magnitude)) if position.side == "long" else magnitude

        accrual = PositionFundingAccrual(
            position_id=position.id,
            vault_id=position.vault_id,
            period_key=period_key,
            funding_rate=q(view.funding_rate),
            position_notional=notional,
            amount=amount,
        )
        try:
            with session.begin_nested():
                session.add(accrual)
                session.flush()
        except IntegrityError:
            # A peer worker inserted the same period first; it also applied the
            # charge, so this pass must not apply it again.
            continue

        apply_funding(position, amount)
        session.add(position)
        touched_vaults.add(position.vault_id)
        accrued += 1

    session.flush()

    # One NAV observation per vault whose positions accrued funding this pass.
    for vault_id in sorted(touched_vaults):
        vault = session.get(Vault, vault_id)
        if vault is not None:
            record_nav_snapshot(session, vault, now=now, trigger="funding")
    session.flush()
    return accrued


# --- expiry ---------------------------------------------------------------


def expire_orders(session: Session, *, now: datetime) -> int:
    """Expire every non-terminal order whose ``expires_at`` has passed.

    A terminal order is a historical fact and is left alone -- the query never
    selects one, and ``transition`` would refuse it anyway. A second run finds
    the rows already ``expired`` and does nothing, which is the idempotency the
    ``expires_at <= now`` plus non-terminal filter buys for free.
    """
    orders = session.exec(
        select(Order).where(
            Order.expires_at.is_not(None),
            Order.expires_at <= now,
            Order.status.not_in(tuple(TERMINAL_STATUSES)),
        )
    ).all()
    expired = 0
    for order in orders:
        transition(session, order, "expired")
        expired += 1
    session.flush()
    return expired


# --- consistency checks ---------------------------------------------------


def run_consistency_checks(session: Session) -> list[str]:
    """Return human-readable findings; never repair.

    Four invariants a healthy paper ledger holds are checked and reported, not
    fixed: a corrupted ledger is a fact an operator must see, and a job that
    silently rewrote it would erase the evidence. The checks are position
    quantity against the net of its market's fills, a paper vault's cash against
    its deposits plus settled PnL, orders whose fills exceed their size, and open
    positions left on a closed vault.
    """
    findings: list[str] = []
    findings.extend(_check_position_quantities(session))
    findings.extend(_check_vault_cash(session))
    findings.extend(_check_overfilled_orders(session))
    findings.extend(_check_closed_vault_positions(session))
    return findings


def _net_fill_quantity(session: Session, vault_id: int, market: str) -> Decimal:
    """The signed net quantity of every fill for one vault-market, from the fills.

    Summed in Python under the money context rather than with ``SUM()`` so the
    total is exact, and signed by ``fill_direction`` so opens add and closes
    subtract -- the net over all-time fills equals the currently-open quantity,
    because every closed leg nets to zero.
    """
    orders = session.exec(
        select(Order.id, Order.action, Order.side).where(
            Order.vault_id == vault_id, Order.market == market
        )
    ).all()
    net = ZERO
    for row in orders:
        quantities = session.exec(
            select(Fill.quantity).where(Fill.order_id == row.id)
        ).all()
        order_quantity = ZERO
        for value in quantities:
            order_quantity = add(order_quantity, value)
        direction = fill_direction(row.action, row.side)
        signed = order_quantity if direction == "long" else neg(order_quantity)
        net = add(net, signed)
    return q(net)


def _check_position_quantities(session: Session) -> list[str]:
    findings: list[str] = []
    for position in _open_positions(session):
        net = _net_fill_quantity(session, position.vault_id, position.market)
        expected = q(position.quantity) if position.side == "long" else q(neg(position.quantity))
        if net != expected:
            findings.append(
                f"position {position.id} ({position.market}) quantity {q(position.quantity)} "
                f"disagrees with net fills {net}"
            )
    return findings


def _vault_baseline(session: Session, vault_id: int) -> Decimal | None:
    """A paper vault's starting cash from its completed deposits and withdrawals.

    Returns ``None`` when the vault has no transactions at all: without a
    recorded baseline there is nothing to reconcile cash against, so the check
    abstains rather than inventing a mismatch for a directly-seeded fixture.
    """
    rows = session.exec(
        select(VaultTransaction.transaction_type, VaultTransaction.asset_amount).where(
            VaultTransaction.vault_id == vault_id,
            VaultTransaction.status == "completed",
        )
    ).all()
    if not rows:
        return None
    baseline = ZERO
    for transaction_type, amount in rows:
        if transaction_type == "deposit":
            baseline = add(baseline, amount)
        elif transaction_type in ("withdraw", "performance_fee"):
            baseline = add(baseline, neg(amount))
        elif transaction_type == "performance_fee_reversal":
            baseline = add(baseline, amount)
    return q(baseline)


def _check_vault_cash(session: Session) -> list[str]:
    findings: list[str] = []
    vaults = session.exec(select(Vault).where(Vault.mode == "paper")).all()
    for vault in vaults:
        baseline = _vault_baseline(session, vault.id)
        if baseline is None:
            continue
        positions = session.exec(
            select(Position.realized_pnl, Position.funding_paid).where(
                Position.vault_id == vault.id
            )
        ).all()
        settled = ZERO
        for realized, funding in positions:
            # Funding moved the position's realized PnL but never vault cash, so
            # it is subtracted back out to leave only what settlement credited.
            settled = add(settled, sub_realized(realized, funding))
        expected = q(add(baseline, settled))
        if q(vault.cash_balance) != expected:
            findings.append(
                f"vault {vault.id} cash {q(vault.cash_balance)} disagrees with "
                f"deposits plus settled PnL {expected}"
            )
    return findings


def sub_realized(realized: Decimal, funding: Decimal) -> Decimal:
    return add(realized, neg(funding))


def _check_overfilled_orders(session: Session) -> list[str]:
    findings: list[str] = []
    orders = session.exec(select(Order.id, Order.quantity, Order.filled_quantity)).all()
    for row in orders:
        if q(row.filled_quantity) > q(row.quantity):
            findings.append(
                f"order {row.id} filled quantity {q(row.filled_quantity)} exceeds "
                f"ordered quantity {q(row.quantity)}"
            )
    return findings


def _check_closed_vault_positions(session: Session) -> list[str]:
    findings: list[str] = []
    closed = {
        row for row in session.exec(select(Vault.id).where(Vault.status == "closed")).all()
    }
    if not closed:
        return findings
    for position in _open_positions(session):
        if position.vault_id in closed:
            findings.append(
                f"open position {position.id} ({position.market}) on closed vault "
                f"{position.vault_id}"
            )
    return findings


# --- the cycle ------------------------------------------------------------


def run_paper_engine_cycle(session: Session, *, now: datetime) -> dict[str, int]:
    """Run the jobs in a documented order and return per-job counts.

    Marks first, so funding accrues on the freshly-marked notional rather than a
    stale one; then evaluates resting limits, so a fill that just crossed is part
    of this cycle's positions; then funding; then expiry; and finally the
    read-only consistency sweep, whose finding count rides back with the rest.
    """
    marked = update_mark_prices(session, now=now)
    filled = evaluate_pending_limit_orders(session, now=now)
    funded = accrue_funding(session, now=now)
    expired = expire_orders(session, now=now)
    findings = run_consistency_checks(session)
    return {
        "marked": marked,
        "filled": filled,
        "funded": funded,
        "expired": expired,
        "consistency_findings": len(findings),
    }
