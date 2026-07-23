"""The batched risk context loader.

One call, three database round trips, and everything the risk rules need to
decide on a single trade intent. The rules built on top of this are pure
functions of the :class:`RiskContext` returned here, so keeping the reads in one
bounded place is what makes a decision reproducible: the rules cannot smuggle in
a fourth query, a second clock read, or a market fetch of their own.

The three round trips are, in order:

1. one joined projection -- agent, deployment, vault, risk limits, risk state
   and the latest NAV snapshot, in a single ``SELECT``;
2. one positions query -- the vault's open positions, keyed by market;
3. one recent-order count -- trade intents for the vault in the trailing window.

Market data is **not** a fourth round trip. It comes from Purp's own shared
normalized snapshot cache (``queries.get_rows_snapshot``); reading it must never
trigger an upstream provider call, and when the cache is warm it touches no
database at all. Freshness is reported, not enforced: a stale market is flagged
on the context and the rules decide what to do about it.

This loader is a **read**. It never writes, never flushes a mutation, and in
particular never creates the ``vault_risk_state`` row when one is absent -- a
missing row is represented by a transient default (see ``_risk_state``) that a
later task's ``ensure_risk_state`` is free to persist.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func
from sqlmodel import Session, select

from ..execution.model import BookQuote, synthesize_book
from ..models import (
    NavSnapshot,
    Position,
    TradeIntent,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)
from ..money import parse_money, q, qs
from ..errors import ErrorCode, V1Error
from ..runtime_auth import RuntimePrincipal
from ..schemas import TradeIntentRequest
from ...models import AgentDeployment, StrategyAgent
from ...services import queries

# The freshness classification is sourced from the runtime market-data reader so
# the risk path and the read path agree on what "stale" means for the same cache
# row. These helpers are private to that module by convention only; the coupling
# is deliberate and preferable to a second, drifting copy of the rules.
from ..runtime_market_data import (
    _cached_market,
    _classify_freshness,
    _decimal,
    _fresh_quotes,
)


# The rate-limit rule (rule 8) asks "how many orders in the last minute?". The
# window is a single fixed span so that the count and the ``max_orders_per_minute``
# limit describe the same minute.
RECENT_ORDER_WINDOW_SECONDS = 60

# The vault's open positions are bounded before they are keyed by market, so a
# pathological vault cannot make the context unbounded. The unique index on
# ``(vault_id, market)`` means the cap only ever bites on genuinely distinct
# markets.
MAX_CONTEXT_POSITIONS = 500

_ZERO = q(Decimal(0))


@dataclass(frozen=True)
class RiskContext:
    """Everything the risk rules need for one trade intent, read in one batch.

    ``now`` is the single clock read taken by the loader. The recent-order
    window is measured from it and the rules must treat it as *the* current
    time, so cooldown, rate-limit and day-boundary rules cannot disagree about
    when "now" is. It is not in the original task interface sketch; it is added
    deliberately to make that single-clock-read guarantee observable rather than
    implicit.
    """

    principal: RuntimePrincipal
    deployment: AgentDeployment
    agent: StrategyAgent
    vault: Vault
    limits: VaultRiskLimits
    state: VaultRiskState
    nav: Decimal
    cash_balance: Decimal
    positions: dict[str, Position]        # keyed by market
    market: BookQuote
    market_freshness_seconds: int
    market_is_stale: bool
    day_start_nav: Decimal
    peak_nav: Decimal
    recent_order_count: int               # in the trailing 60 s, for RATE_LIMIT
    last_intent_at: datetime | None
    now: datetime


def book_quote_snapshot(book: BookQuote) -> dict[str, str | bool]:
    """Render a :class:`BookQuote` as JSON-safe canonical decimal strings.

    Task 4 left a reproducibility gap: an order and its fills do not persist the
    book they were priced against, and ``RiskDecision.market_snapshot_id`` points
    at the legacy ``market_snapshots`` table, whose columns are ``float`` and
    carry no bid/ask/volume. A fill is therefore reproducible from the request,
    not from a stored row.

    This loader is where the authoritative :class:`BookQuote` is produced, so it
    is exposed two ways: as ``RiskContext.market`` for the rules, and -- through
    this helper -- as a plain ``dict`` the orchestration task can persist
    verbatim inside an existing JSON column (e.g. ``RiskDecision.rules_evaluated``)
    with no schema change. Closing the gap properly still needs a dedicated
    ``BookQuote`` column and its own migration; that is out of scope here.
    """
    return {
        "bid": qs(book.bid),
        "ask": qs(book.ask),
        "mark": qs(book.mark),
        "recent_volume": qs(book.recent_volume),
        "synthetic": book.synthetic,
    }


def _load_projection(session: Session, principal: RuntimePrincipal):
    """Round trip 1: agent + deployment + vault + limits + state + latest NAV.

    ``VaultRiskState`` and ``NavSnapshot`` are outer-joined: a vault may have no
    risk-state row yet (this loader must not create one) and no NAV snapshot yet,
    and neither absence should hide the vault. The latest snapshot is selected by
    a correlated scalar subquery so the whole projection is one ``SELECT``.
    """
    latest_nav_id = (
        select(NavSnapshot.id)
        .where(NavSnapshot.vault_id == Vault.id)
        .order_by(NavSnapshot.timestamp.desc(), NavSnapshot.id.desc())
        .limit(1)
        .correlate(Vault)
        .scalar_subquery()
    )
    statement = (
        select(StrategyAgent, AgentDeployment, Vault, VaultRiskLimits, VaultRiskState, NavSnapshot)
        .join(
            AgentDeployment,
            (AgentDeployment.agent_id == StrategyAgent.id)
            & (AgentDeployment.id == principal.deployment_id),
        )
        .join(Vault, Vault.agent_id == StrategyAgent.id)
        .join(VaultRiskLimits, VaultRiskLimits.vault_id == Vault.id)
        .outerjoin(VaultRiskState, VaultRiskState.vault_id == Vault.id)
        .outerjoin(NavSnapshot, NavSnapshot.id == latest_nav_id)
        .where(StrategyAgent.id == principal.agent_id)
    )
    projection = session.exec(statement).one_or_none()
    if projection is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime vault context is unavailable for risk evaluation",
        )
    return projection


def _load_positions(session: Session, vault_id: int) -> dict[str, Position]:
    """Round trip 2: the vault's open positions, keyed by market.

    The unique ``(vault_id, market)`` index makes the market a safe dict key: at
    most one open position per market, so no row silently overwrites another.
    """
    positions = session.exec(
        select(Position)
        .where(Position.vault_id == vault_id, Position.status == "open")
        .order_by(Position.market, Position.id)
        .limit(MAX_CONTEXT_POSITIONS)
    ).all()
    return {position.market: position for position in positions}


def _count_recent_orders(session: Session, vault_id: int, now: datetime) -> int:
    """Round trip 3: trade intents for the vault in the trailing window.

    The count is of ``trade_intents``, not ``orders``: an order carries no
    creation timestamp (only ``submitted_at`` / ``updated_at``, which a late fill
    moves), whereas every order placement begins as exactly one trade intent with
    a clean ``created_at``. Counting intents therefore measures "orders placed in
    the last minute" and additionally counts intents that were rejected before an
    order existed -- which is the more conservative reading for a rate limit. The
    window's lower bound is derived from the same ``now`` the context reports, so
    the rate-limit and cooldown rules cannot disagree about the current minute.

    Readiness-test intents are excluded: a readiness run places its trade
    intents against the agent's real paper vault (see ``runtime_telemetry.py``),
    so counting them here would let a readiness run in the trailing window
    spuriously rate-limit the agent's first genuine orders. This mirrors the
    codebase's existing convention for public/performance reads --
    ``public_trade_intents_statement()`` in ``runtime_telemetry.py``.
    """
    window_start = now - timedelta(seconds=RECENT_ORDER_WINDOW_SECONDS)
    return session.exec(
        select(func.count(TradeIntent.id)).where(
            TradeIntent.vault_id == vault_id,
            TradeIntent.created_at >= window_start,
            TradeIntent.is_readiness_test.is_(False),
        )
    ).one()


def _risk_state(state: VaultRiskState | None, vault_id: int) -> VaultRiskState:
    """The stored risk state, or a transient default when none exists yet.

    A missing row is normal for a vault that has never traded. Creating it here
    would make a read write, and the manual-reset / close-only bookkeeping on
    that row belongs to a later task's ``ensure_risk_state``. Returning an
    unpersisted default instead keeps ``state`` a non-optional ``VaultRiskState``
    for the rules while writing nothing: the object is constructed but never
    added to the session, so autoflush has nothing to insert. Its defaults --
    ``close_only=False``, ``state_version=0``, ``day_start_nav``/``peak_nav`` of
    zero, ``last_intent_at=None`` -- read as "risk state not yet established",
    which the bootstrapping task resolves from the current NAV.
    """
    if state is not None:
        return state
    return VaultRiskState(vault_id=vault_id)


def _market_book(session: Session, market: str) -> tuple[BookQuote, int, bool]:
    """The authoritative book for ``market`` from the shared normalized cache.

    Returns ``(book, freshness_seconds, is_stale)``. Staleness is reported, never
    raised: a stale book still prices, and rule ``rule_market_data_fresh`` is what
    decides to reject on it. A market that is entirely absent from the cache, or
    present with no mark price, is a harder failure -- there is no book to reason
    about -- and raises ``MARKET_UNAVAILABLE``.
    """
    snapshot = queries.get_rows_snapshot(session)
    row = _cached_market(snapshot.rows, market)
    if row is None or row.get("price") is None:
        raise V1Error(
            409,
            ErrorCode.MARKET_UNAVAILABLE,
            "Market data is unavailable for risk evaluation",
            {"market": market},
        )

    if row.get("age_seconds") is None:
        # No usable timestamp: the book still prices from its mark, but its age
        # is unknowable, which is exactly the case the rules must treat as stale.
        freshness_seconds = max(0, int(snapshot.age_seconds))
        is_stale = True
    else:
        freshness_seconds, freshness = _classify_freshness(
            row, market=market, cache_age_seconds=snapshot.age_seconds
        )
        is_stale = freshness == "stale"

    bid_str, ask_str, _spread = _fresh_quotes(row, cache_age_seconds=snapshot.age_seconds)
    bid = parse_money(bid_str) if bid_str is not None else None
    ask = parse_money(ask_str) if ask_str is not None else None
    mark = parse_money(_decimal(row.get("price")))
    volume_raw = row.get("volume_24h")
    volume = parse_money(_decimal(volume_raw)) if volume_raw is not None else _ZERO

    book = synthesize_book(mark, bid, ask, volume)
    return book, freshness_seconds, is_stale


def load_risk_context(
    session: Session,
    principal: RuntimePrincipal,
    request: TradeIntentRequest,
) -> RiskContext:
    """Gather the risk context for ``request`` in exactly three round trips.

    ``now`` is read once, up front, and threaded through both the recent-order
    window and the returned context so every time-dependent rule sees the same
    instant.
    """
    now = datetime.now(timezone.utc)

    agent, deployment, vault, limits, state, nav_snapshot = _load_projection(
        session, principal
    )
    positions = _load_positions(session, vault.id)
    recent_order_count = _count_recent_orders(session, vault.id, now)

    book, freshness_seconds, is_stale = _market_book(session, request.market)

    risk_state = _risk_state(state, vault.id)

    # NAV and cash come from the latest snapshot when one exists, so both read
    # from the same instant; the vault row is the fallback before any snapshot.
    if nav_snapshot is not None:
        nav = q(nav_snapshot.net_assets)
        cash_balance = q(nav_snapshot.cash_balance)
    else:
        nav = q(vault.net_asset_value)
        cash_balance = q(vault.cash_balance)

    return RiskContext(
        principal=principal,
        deployment=deployment,
        agent=agent,
        vault=vault,
        limits=limits,
        state=risk_state,
        nav=nav,
        cash_balance=cash_balance,
        positions=positions,
        market=book,
        market_freshness_seconds=freshness_seconds,
        market_is_stale=is_stale,
        day_start_nav=q(risk_state.day_start_nav),
        peak_nav=q(risk_state.peak_nav),
        recent_order_count=recent_order_count,
        last_intent_at=risk_state.last_intent_at,
        now=now,
    )
