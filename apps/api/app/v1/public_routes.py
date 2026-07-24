"""Public, unauthenticated marketplace explore endpoint.

``GET /v1/explore/agents`` is the only public list surface for agents/vaults.
It reads ``VaultMarketplaceMetrics`` only -- never recomputes NAV or
performance per request -- so it stays a cheap indexed scan regardless of how
expensive the underlying accounting job is. See
``app/v1/vaults/marketplace_metrics.py`` for the precomputation this endpoint
depends on and ``app/v1/public_cursor.py`` for the opaque keyset cursor.

Every sortable score here (``trending_score``, ``risk_adjusted_score``,
``return_7d``, ``return_30d``, ``aum``, ``max_drawdown``) lives in a
``PreciseNumeric`` column, which ``app/v1/models.py::PreciseNumeric`` stores
as plain TEXT on SQLite to stay exact -- "no V1 query compares or aggregates
these columns in SQL" is the rule that type documents. A SQL ``ORDER
BY``/``WHERE`` on one of them would therefore sort lexicographically instead
of numerically on SQLite (and would diverge from PostgreSQL behavior even
where it "worked").

Instead, ``VaultMarketplaceMetrics`` carries a paired ``*_rank`` int64
column for each sortable metric (``trending_rank``, ``risk_adjusted_rank``,
``return_7d_rank``, ``return_30d_rank``, ``aum_rank``, ``drawdown_rank``),
computed by ``refresh_marketplace_metrics`` via ``money.decimal_to_rank``:
the exact Decimal scaled by 1e9 and quantized to the nearest integer, then
saturating-clamped into ``[-(2**63-1), 2**63-1]``. This endpoint filters
eligibility, every non-decimal predicate (mode, market, strategy,
deposits_open, min_track_days, the name/ticker prefix), *and* orders/paginates
entirely in SQL against these int64 ranks -- a single indexed ``SELECT ...
ORDER BY ... LIMIT`` with a keyset ``WHERE``, not an unbounded load-then-sort.
``max_drawdown`` filtering also compares against ``drawdown_rank``.

Two things follow from ranks being an integer *scaling* of the exact value,
not the value itself:

- **Ordering precision is ~1e-9.** Two Decimal values that differ by less
  than roughly one part in a billion can map to the same rank and therefore
  compare equal in SQL; the ``vault_id DESC`` tie-break then decides their
  relative order. This is a documented, acceptable approximation for
  ranking -- every response payload still serializes the exact Decimal
  string (via ``qs()``/``q()``), never the rank.
- **Ranks saturate rather than overflow.** A Decimal magnitude large enough
  that ``value * 1e9`` would not fit in a signed 64-bit integer is clamped to
  ``+/-(2**63-1)`` instead of raising or wrapping, so an absurd AUM (or any
  other metric) can never crash the refresh job or corrupt ordering -- it
  just sorts as the most extreme value representable.

``NULL`` metrics keep ``NULL`` ranks and always sort last regardless of sort
direction (``drawdown`` sorts ascending; every other sort key sorts
descending), via a ``CASE WHEN rank IS NULL THEN 1 ELSE 0 END`` ordering
prefix -- portable across SQLite (which has no ``NULLS LAST``) and
PostgreSQL. ``newest`` is the one sort key that isn't a rank at all: it
orders directly on ``StrategyAgent.created_at``, which is never NULL and has
no PreciseNumeric precision problem.

No authentication, no owner wallet, no investor data: every card exposes only
what a logged-out visitor is meant to see. The public developer identity is a
truncated wallet address with an optional display name, never the address
itself.

``GET /v1/explore/stats`` is the sibling aggregate endpoint: four
marketplace-wide numbers (eligible agent count, total priced AUM, distinct
investor count, 24h trade count) computed from a bounded, fixed number of
queries -- never a per-vault loop -- regardless of catalog size. See
``explore_stats_endpoint`` for the exact query shape and why each of the
three queries is necessary.

``GET /v1/public/agents/{agent_id}`` is the third public surface: the full
projection for one published agent. Unlike the list endpoint, it is allowed
to compute NAV and performance live (``compute_nav``/``compute_performance``)
-- a single-resource detail read is exactly the "reads each vault's own
price/position series" case the marketplace-metrics precompute job's own
docstring calls out as acceptable, and a detail page must not lag behind the
metrics-refresh job's cadence just to reflect a just-published agent.
Eligibility (not archived, published, public, has a vault) is identical to
``explore_agents_endpoint``'s, and a private/unpublished/archived/nonexistent
agent id all produce the exact same typed 404 body -- the response must never
let a caller distinguish "exists but hidden" from "does not exist".
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, and_, case, cast, func, or_
from sqlmodel import Session, select

from ..database import get_session
from ..models import AgentDeployment, AgentProfileVersion, StrategyAgent
from .errors import ErrorCode, V1Error
from .models import (
    Fill,
    NavSnapshot,
    Order,
    Position,
    User,
    Vault,
    VaultAccount,
    VaultMarketplaceMetrics,
    VaultRiskState,
)
from .money import add, decimal_to_rank, div, q, qs
from .public_cursor import decode_cursor, encode_cursor
from .schemas import (
    ExploreAgentCardOut,
    ExploreDeveloperOut,
    ExplorePageOut,
    ExploreStatsOut,
    PublicAgentDetailOut,
    PublicAgentRefOut,
    PublicDataFreshnessOut,
    PublicDeveloperRefOut,
    PublicRiskSummaryOut,
    VaultPerformanceOut,
)
from .vaults.nav import compute_nav
from .vaults.public_projection import public_vault_out
from .vaults.returns import compute_performance
from .vaults.runtime_status import latest_deployment, runtime_status_from_deployment


public_router = APIRouter(prefix="/v1", tags=["v1-public"])


# --- sort keys -------------------------------------------------------------

# Each sort key maps to the column it orders by (an int64 `*_rank` column for
# every Decimal metric, or `StrategyAgent.created_at` for `newest`), its
# direction, and whether NULLs are possible on that column. Every direction
# is DESC NULLS LAST except `drawdown`, which is explicitly ascending (lowest
# drawdown first) per the marketplace contract; NULLs still sort last there.
_SORT_FIELDS: dict[str, tuple[object, Literal["asc", "desc"], bool]] = {
    "trending": (VaultMarketplaceMetrics.trending_rank, "desc", True),
    "risk_adjusted": (VaultMarketplaceMetrics.risk_adjusted_rank, "desc", True),
    "return_7d": (VaultMarketplaceMetrics.return_7d_rank, "desc", True),
    "return_30d": (VaultMarketplaceMetrics.return_30d_rank, "desc", True),
    "aum": (VaultMarketplaceMetrics.aum_rank, "desc", True),
    "drawdown": (VaultMarketplaceMetrics.drawdown_rank, "asc", True),
    "newest": (StrategyAgent.created_at, "desc", False),
}

_SPARKLINE_LIMIT = 32

# Public mode names differ from the internal vault mode: `restricted_live`
# reads as `live` on every public surface, and never leaks the internal name.
_MODE_PUBLIC_TO_INTERNAL = {"paper": "paper", "shadow": "shadow", "live": "restricted_live"}
_MODE_INTERNAL_TO_PUBLIC = {"paper": "paper", "shadow": "shadow", "restricted_live": "live"}

# LIKE wildcard escaping: `%`/`_` (and the escape character itself) in a
# user-supplied `q`/`market` value must match literally, not as SQL wildcard
# syntax, or a value like `q=a_b` would broaden to "a" + any-one-char + "b"
# instead of the literal string "a_b".
_LIKE_ESCAPE = "\\"


def _escape_like(value: str) -> str:
    return (
        value.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )


def _row_sort_value(sort: str, metrics: VaultMarketplaceMetrics, agent: StrategyAgent):
    """The value of the row's sort column, read off the already-loaded ORM row."""
    if sort == "newest":
        return agent.created_at
    column, _direction, _nullable = _SORT_FIELDS[sort]
    return getattr(metrics, column.key)


def _encode_sort_value(sort: str, value) -> str | None:
    if value is None:
        return None
    if sort == "newest":
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(value)


def _decode_sort_value(sort: str, raw: str | None):
    if raw is None:
        return None
    if sort == "newest":
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as error:
            raise V1Error(422, ErrorCode.CURSOR_INVALID, "cursor value is not a valid timestamp") from error
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    try:
        return int(raw)
    except ValueError as error:
        raise V1Error(422, ErrorCode.CURSOR_INVALID, "cursor value is not a valid integer") from error


def _order_by_clauses(sort: str) -> list:
    column, direction, nullable = _SORT_FIELDS[sort]
    clauses = []
    if nullable:
        clauses.append(case((column.is_(None), 1), else_=0))
    clauses.append(column.desc() if direction == "desc" else column.asc())
    clauses.append(VaultMarketplaceMetrics.vault_id.desc())
    return clauses


def _keyset_predicate(sort: str, cursor_value, cursor_id: int):
    """A SQL predicate selecting rows that come strictly after the cursor.

    Mirrors keyset-pagination semantics for a ``(rank DESC/ASC NULLS LAST,
    vault_id DESC)`` ordering: tie on value -> smaller ``vault_id``; NULL
    cursor -> only the rest of the NULLS-LAST block; otherwise
    direction-aware ``<``/``>``, with NULLs always sorting after any non-null
    cursor value.
    """
    column, direction, nullable = _SORT_FIELDS[sort]
    vault_id_col = VaultMarketplaceMetrics.vault_id
    if cursor_value is None:
        return and_(column.is_(None), vault_id_col < cursor_id)
    tie = and_(column == cursor_value, vault_id_col < cursor_id)
    beyond = column < cursor_value if direction == "desc" else column > cursor_value
    conditions = [tie, beyond]
    if nullable:
        conditions.append(column.is_(None))
    return or_(*conditions)


def _truncate_address(address: str) -> str:
    if len(address) <= 10:
        return address
    return f"{address[:6]}…{address[-4:]}"


def _batched_daily_closes(
    session: Session, vault_ids: list[int], *, now: datetime
) -> dict[int, list[str]]:
    """Up to 32 most recent UTC-daily closes per vault, one batched query.

    Mirrors ``vaults/returns.py::daily_series`` (last complete snapshot per
    UTC day) but for every vault on the page at once, so a page of N cards
    costs one extra query instead of N. ``share_price`` is read into Python
    and never compared/ordered in SQL (see the module docstring).
    """
    if not vault_ids:
        return {}
    rows = session.exec(
        select(NavSnapshot.vault_id, NavSnapshot.timestamp, NavSnapshot.share_price)
        .where(
            NavSnapshot.vault_id.in_(vault_ids),
            NavSnapshot.status == "complete",
        )
        .order_by(NavSnapshot.vault_id, NavSnapshot.id)
    ).all()

    per_vault_days: dict[int, dict[date, Decimal]] = defaultdict(dict)
    for vault_id, timestamp, share_price in rows:
        ts = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
        per_vault_days[vault_id][ts.date()] = q(share_price)

    result: dict[int, list[str]] = {}
    for vault_id in vault_ids:
        ordered = sorted(per_vault_days.get(vault_id, {}).items())[-_SPARKLINE_LIMIT:]
        result[vault_id] = [qs(price) for _, price in ordered]
    return result


def _capacity_remaining(capacity: Decimal, aum: Decimal | None) -> str | None:
    if capacity <= 0:
        return None  # 0 means uncapped
    if aum is None:
        return None  # NAV unavailable: remaining capacity is unknowable
    remaining = capacity - aum
    if remaining < 0:
        remaining = Decimal(0)
    return qs(remaining)


def _developer_identity(
    agent: StrategyAgent, users_by_id: dict[int, User]
) -> tuple[int | None, str]:
    """``(user_id, display_name)`` for the public developer identity.

    Shared by every public/investor-facing card and detail projection so
    "chosen display name, else truncated wallet address" cannot drift between
    them.
    """
    user = users_by_id.get(agent.owner_user_id) if agent.owner_user_id is not None else None
    if user is not None and user.display_name:
        return user.id, user.display_name
    return agent.owner_user_id, _truncate_address(agent.owner_address)


def _developer_out(agent: StrategyAgent, users_by_id: dict[int, User]) -> ExploreDeveloperOut:
    user_id, display_name = _developer_identity(agent, users_by_id)
    return ExploreDeveloperOut(id=user_id, display_name=display_name)


def _public_developer_out(
    agent: StrategyAgent, users_by_id: dict[int, User]
) -> PublicDeveloperRefOut:
    user_id, display_name = _developer_identity(agent, users_by_id)
    return PublicDeveloperRefOut(id=user_id, display_name=display_name)


@public_router.get(
    "/explore/agents",
    response_model=ExplorePageOut,
    summary="Browse published public agents/vaults (cursor-paginated, no auth)",
    description=(
        "Reads only the precomputed VaultMarketplaceMetrics snapshot; never "
        "recomputes NAV per request. Default ranking mixes return, adoption, "
        "and freshness so it is never pure raw-return chasing."
    ),
)
def explore_agents_endpoint(
    sort: Literal[
        "trending", "risk_adjusted", "return_7d", "return_30d", "aum", "drawdown", "newest"
    ] = Query(default="trending"),
    mode: Literal["paper", "shadow", "live"] | None = Query(default=None),
    market: str | None = Query(default=None),
    strategy: str | None = Query(default=None),
    min_track_days: int | None = Query(default=None, ge=0),
    max_drawdown: str | None = Query(default=None),
    deposits_open: bool | None = Query(default=None),
    q_: str | None = Query(default=None, alias="q", max_length=120),
    limit: int = Query(default=24, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    cursor_value_raw: str | None = None
    cursor_id: int | None = None
    if cursor is not None:
        cursor_value_raw, cursor_id = decode_cursor(cursor, expected_sort=sort)

    max_drawdown_threshold: Decimal | None = None
    if max_drawdown is not None:
        try:
            max_drawdown_threshold = Decimal(max_drawdown)
        except InvalidOperation as error:
            raise V1Error(422, ErrorCode.VALIDATION_ERROR, "max_drawdown is not a valid decimal") from error

    # Eligibility mirrors marketplace_metrics.refresh_marketplace_metrics
    # exactly: not archived, published, public.
    statement = (
        select(VaultMarketplaceMetrics, StrategyAgent, Vault)
        .join(StrategyAgent, StrategyAgent.id == VaultMarketplaceMetrics.agent_id)
        .join(Vault, Vault.id == VaultMarketplaceMetrics.vault_id)
        .where(
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
    )

    if mode is not None:
        statement = statement.where(VaultMarketplaceMetrics.mode == _MODE_PUBLIC_TO_INTERNAL[mode])
    if market is not None:
        statement = statement.where(
            cast(VaultMarketplaceMetrics.markets, String).like(
                f'%"{_escape_like(market)}"%', escape=_LIKE_ESCAPE
            )
        )
    if strategy is not None:
        statement = statement.where(VaultMarketplaceMetrics.strategy_category == strategy)
    if min_track_days is not None:
        statement = statement.where(
            VaultMarketplaceMetrics.vault_age_seconds >= min_track_days * 86400
        )
    if deposits_open is not None:
        statement = statement.where(VaultMarketplaceMetrics.deposits_open == deposits_open)
    if q_:
        needle = _escape_like(q_.lower())
        statement = statement.where(
            or_(
                StrategyAgent.name.ilike(f"{needle}%", escape=_LIKE_ESCAPE),
                StrategyAgent.ticker.ilike(f"{needle}%", escape=_LIKE_ESCAPE),
            )
        )
    if max_drawdown_threshold is not None:
        threshold_rank = decimal_to_rank(max_drawdown_threshold)
        statement = statement.where(
            VaultMarketplaceMetrics.drawdown_rank.is_not(None),
            VaultMarketplaceMetrics.drawdown_rank >= threshold_rank,
        )

    if cursor is not None:
        parsed_cursor_value = _decode_sort_value(sort, cursor_value_raw)
        statement = statement.where(_keyset_predicate(sort, parsed_cursor_value, cursor_id))

    # A single SELECT: eligibility, every filter (including max_drawdown, via
    # drawdown_rank), ordering, and the keyset WHERE all happen in SQL. LIMIT
    # bounds the rows this request ever loads to page size + 1, regardless of
    # total marketplace size.
    statement = statement.order_by(*_order_by_clauses(sort)).limit(limit + 1)
    rows = session.exec(statement).all()

    has_next = len(rows) > limit
    page_rows = rows[:limit]

    vault_ids = [metrics.vault_id for metrics, _agent, _vault in page_rows]
    sparklines = _batched_daily_closes(session, vault_ids, now=datetime.now(timezone.utc))

    owner_user_ids = sorted(
        {agent.owner_user_id for _m, agent, _v in page_rows if agent.owner_user_id is not None}
    )
    users_by_id: dict[int, User] = {}
    if owner_user_ids:
        user_rows = session.exec(select(User).where(User.id.in_(owner_user_ids))).all()
        users_by_id = {user.id: user for user in user_rows}

    items: list[ExploreAgentCardOut] = []
    for metrics, agent, vault in page_rows:
        items.append(
            ExploreAgentCardOut(
                agent_id=agent.id,
                vault_id=metrics.vault_id,
                name=agent.name,
                slug=agent.slug,
                ticker=agent.ticker,
                avatar_url=agent.avatar_url,
                developer=_developer_out(agent, users_by_id),
                mode=_MODE_INTERNAL_TO_PUBLIC.get(metrics.mode, "paper"),
                runtime_status=metrics.runtime_status,
                return_7d=qs(metrics.return_7d) if metrics.return_7d is not None else None,
                return_30d=qs(metrics.return_30d) if metrics.return_30d is not None else None,
                max_drawdown=qs(metrics.max_drawdown) if metrics.max_drawdown is not None else None,
                aum=qs(metrics.aum) if metrics.aum is not None else None,
                share_price=qs(metrics.share_price) if metrics.share_price is not None else None,
                vault_age_seconds=metrics.vault_age_seconds,
                strategy_category=metrics.strategy_category,
                capacity=qs(vault.capacity),
                capacity_remaining=_capacity_remaining(q(vault.capacity), metrics.aum),
                performance_fee_bps=vault.performance_fee_bps,
                deposits_open=metrics.deposits_open,
                nav_status=metrics.nav_status,
                sparkline=sparklines.get(metrics.vault_id, []),
            )
        )

    next_cursor: str | None = None
    if has_next and page_rows:
        last_metrics, last_agent, _last_vault = page_rows[-1]
        last_value = _row_sort_value(sort, last_metrics, last_agent)
        next_cursor = encode_cursor(sort, _encode_sort_value(sort, last_value), last_metrics.vault_id)

    return ExplorePageOut(
        items=items, next_cursor=next_cursor, as_of=datetime.now(timezone.utc)
    )


@public_router.get(
    "/explore/stats",
    response_model=ExploreStatsOut,
    summary="Aggregate marketplace statistics across every eligible public agent (no auth)",
    description=(
        "Reads VaultMarketplaceMetrics for the eligible catalog, plus one "
        "distinct-investor query and one 24h-fill-count query -- three bounded "
        "queries total, never a per-vault loop."
    ),
)
def explore_stats_endpoint(session: Session = Depends(get_session)):
    now = datetime.now(timezone.utc)

    # Query 1: a narrow projection over the eligible catalog -- only the
    # columns this endpoint actually aggregates, not full ORM rows. Eligibility
    # mirrors marketplace_metrics.refresh_marketplace_metrics and
    # explore_agents_endpoint exactly: not archived, published, public.
    # `aum`/`computed_at` are PreciseNumeric/plain columns respectively; the
    # sum below happens in Python over exact Decimals, never in SQL, for the
    # same reason explore_agents_endpoint never orders/compares aum in SQL
    # (see the module docstring): aum is TEXT-affinity on SQLite and a SQL
    # SUM would be a lexicographic, not numeric, aggregation there. This is
    # bounded only by catalog size for a narrow projection (a handful of
    # columns per eligible vault) -- acceptable, and no different in kind from
    # PreciseNumeric's existing "read into Python, never aggregate in SQL"
    # rule.
    rows = session.exec(
        select(
            VaultMarketplaceMetrics.vault_id,
            VaultMarketplaceMetrics.aum,
            VaultMarketplaceMetrics.nav_status,
            VaultMarketplaceMetrics.computed_at,
        )
        .join(StrategyAgent, StrategyAgent.id == VaultMarketplaceMetrics.agent_id)
        .where(
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
    ).all()

    agent_count = len(rows)
    vault_ids = [vault_id for vault_id, _aum, _nav_status, _computed_at in rows]

    priced_aums = [
        aum for _vault_id, aum, nav_status, _computed_at in rows
        if nav_status == "complete" and aum is not None
    ]
    unpriced_vault_count = sum(
        1 for _vault_id, _aum, nav_status, _computed_at in rows if nav_status == "unavailable"
    )
    total_aum: Decimal | None = None
    for aum in priced_aums:
        total_aum = aum if total_aum is None else add(total_aum, aum)

    computed_ats = [computed_at for _vault_id, _aum, _nav_status, computed_at in rows]
    as_of = max(computed_ats) if computed_ats else now
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)

    # Query 2: distinct investors across the whole eligible catalog. The
    # per-vault `investor_count` on VaultMarketplaceMetrics cannot answer this
    # -- summing it would double-count a user holding shares in more than one
    # vault -- so a second, still-bounded (one round trip, no loop) query over
    # VaultAccount is necessary and allowed.
    investor_count = session.exec(
        select(func.count(func.distinct(VaultAccount.user_id))).where(
            VaultAccount.vault_id.in_(vault_ids), VaultAccount.share_balance > 0
        )
    ).one()

    # Query 3: 24h fill count, batched across every eligible vault's orders in
    # one query rather than one query per vault.
    trades_24h = session.exec(
        select(func.count(Fill.id))
        .join(Order, Order.id == Fill.order_id)
        .where(Order.vault_id.in_(vault_ids), Fill.created_at >= now - timedelta(hours=24))
    ).one()

    return ExploreStatsOut(
        agent_count=agent_count,
        total_paper_aum=qs(total_aum) if total_aum is not None else None,
        investor_count=int(investor_count),
        trades_24h=int(trades_24h),
        unpriced_vault_count=unpriced_vault_count,
        as_of=as_of,
    )


# --- GET /v1/public/agents/{agent_id} ---------------------------------------

_ZERO = q(Decimal(0))


def _open_positions(positions: list[Position]) -> list[Position]:
    return [p for p in positions if p.status == "open" and q(p.quantity) != 0]


def _largest_position_pct(positions: list[Position], nav: Decimal | None) -> str | None:
    """Largest open position's notional as a fraction of NAV.

    Null (never zero) whenever NAV is unavailable or no position is open --
    "unavailable" must stay an explicit state, not a fabricated 0%.
    """
    open_positions = _open_positions(positions)
    if nav is None or nav <= 0 or not open_positions:
        return None
    largest = max(q(p.notional).copy_abs() for p in open_positions)
    return qs(q(div(largest, nav)))


def _market_concentration_pct(positions: list[Position]) -> str | None:
    """The single most-exposed market's share of total gross open exposure.

    Null when no position is open. (The vault_id/market unique index means
    at most one open position per market, so "market" and "position" totals
    coincide today, but this sums by market rather than assuming that stays
    true.)
    """
    open_positions = _open_positions(positions)
    if not open_positions:
        return None
    by_market: dict[str, Decimal] = {}
    total = _ZERO
    for position in open_positions:
        exposure = q(position.notional).copy_abs()
        by_market[position.market] = q(add(by_market.get(position.market, _ZERO), exposure))
        total = q(add(total, exposure))
    if total <= 0:
        return None
    return qs(q(div(max(by_market.values()), total)))


def _agent_detail_eligible(
    session: Session, agent_id: int
) -> tuple[StrategyAgent, Vault] | None:
    """The (agent, vault) pair for ``agent_id`` iff it is publicly visible.

    Eligibility mirrors ``explore_agents_endpoint`` exactly: not archived,
    published, public, and linked to a vault. A private, unpublished,
    archived, vault-less, or nonexistent agent id all fail this the same
    way -- returning ``None`` -- so the caller can raise one indistinguishable
    404.
    """
    return session.exec(
        select(StrategyAgent, Vault)
        .join(Vault, Vault.id == StrategyAgent.vault_id)
        .where(
            StrategyAgent.id == agent_id,
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
    ).first()


@public_router.get(
    "/public/agents/{agent_id}",
    response_model=PublicAgentDetailOut,
    summary="Read one published public agent's full projection (no auth)",
    description=(
        "Computes NAV and performance live for this single vault (allowed -- "
        "unlike the list endpoint, a detail read is bounded to one vault's own "
        "series). Private, unpublished, archived, and nonexistent agent ids all "
        "return the identical typed 404 body."
    ),
)
def public_agent_detail_endpoint(agent_id: int, session: Session = Depends(get_session)):
    row = _agent_detail_eligible(session, agent_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    agent, vault = row
    now = datetime.now(timezone.utc)

    users_by_id: dict[int, User] = {}
    if agent.owner_user_id is not None:
        user = session.get(User, agent.owner_user_id)
        if user is not None:
            users_by_id[user.id] = user

    profile = None
    if agent.active_profile_version_id is not None:
        profile = session.get(AgentProfileVersion, agent.active_profile_version_id)
    strategy_category = profile.trading_style if profile is not None else ""

    deployments = session.exec(
        select(AgentDeployment).where(AgentDeployment.agent_id == agent.id)
    ).all()
    runtime_status = runtime_status_from_deployment(latest_deployment(deployments))

    nav_result = compute_nav(session, vault, now=now)
    nav_status = "complete" if nav_result.available else "unavailable"
    aum = nav_result.net_asset_value if nav_result.available else None

    latest_complete_at = session.exec(
        select(func.max(NavSnapshot.timestamp)).where(
            NavSnapshot.vault_id == vault.id, NavSnapshot.status == "complete"
        )
    ).one()
    if latest_complete_at is not None and latest_complete_at.tzinfo is None:
        latest_complete_at = latest_complete_at.replace(tzinfo=timezone.utc)

    performance = compute_performance(session, vault, now=now)
    performance_out: VaultPerformanceOut | None = None
    if nav_status == "complete":
        performance_out = VaultPerformanceOut(
            return_24h=qs(performance.return_24h) if performance.return_24h is not None else None,
            return_7d=qs(performance.return_7d) if performance.return_7d is not None else None,
            return_30d=qs(performance.return_30d) if performance.return_30d is not None else None,
            return_all_time=(
                qs(performance.return_all_time) if performance.return_all_time is not None else None
            ),
            current_drawdown=(
                qs(performance.current_drawdown) if performance.current_drawdown is not None else None
            ),
            max_drawdown=qs(performance.max_drawdown) if performance.max_drawdown is not None else None,
            volatility=qs(performance.volatility) if performance.volatility is not None else None,
            best_day=qs(performance.best_day) if performance.best_day is not None else None,
            worst_day=qs(performance.worst_day) if performance.worst_day is not None else None,
            win_rate=qs(performance.win_rate) if performance.win_rate is not None else None,
            profit_factor=qs(performance.profit_factor) if performance.profit_factor is not None else None,
            average_leverage=(
                qs(performance.average_leverage) if performance.average_leverage is not None else None
            ),
            peak_leverage=qs(performance.peak_leverage) if performance.peak_leverage is not None else None,
            trade_count=performance.trade_count,
            vault_age_seconds=performance.vault_age_seconds,
            calculation_version=performance.calculation_version,
        )

    positions = session.exec(
        select(Position).where(Position.vault_id == vault.id, Position.status == "open")
    ).all()

    risk = PublicRiskSummaryOut(
        max_drawdown=qs(performance.max_drawdown) if performance.max_drawdown is not None else None,
        current_drawdown=(
            qs(performance.current_drawdown) if performance.current_drawdown is not None else None
        ),
        average_leverage=(
            qs(performance.average_leverage) if performance.average_leverage is not None else None
        ),
        peak_leverage=qs(performance.peak_leverage) if performance.peak_leverage is not None else None,
        largest_position_pct=_largest_position_pct(positions, aum),
        market_concentration_pct=_market_concentration_pct(positions),
        worst_day=qs(performance.worst_day) if performance.worst_day is not None else None,
    )

    investor_count = session.exec(
        select(func.count(VaultAccount.id)).where(
            VaultAccount.vault_id == vault.id, VaultAccount.share_balance > 0
        )
    ).one()

    risk_state_row = session.get(VaultRiskState, vault.id)
    close_only = bool(risk_state_row.close_only) if risk_state_row is not None else False
    if risk_state_row is not None and risk_state_row.close_only and risk_state_row.close_only_reason:
        risk_state_label = risk_state_row.close_only_reason
    else:
        risk_state_label = "normal"

    return PublicAgentDetailOut(
        agent=PublicAgentRefOut(
            id=agent.id,
            name=agent.name,
            slug=agent.slug,
            ticker=agent.ticker,
            avatar_url=agent.avatar_url,
            description=agent.description,
            strategy_category=strategy_category,
            created_at=agent.created_at,
        ),
        developer=_public_developer_out(agent, users_by_id),
        mode=_MODE_INTERNAL_TO_PUBLIC.get(vault.mode, "paper"),
        runtime_status=runtime_status,
        vault=public_vault_out(vault),
        performance=performance_out,
        risk=risk,
        investor_count=int(investor_count),
        capacity_remaining=_capacity_remaining(q(vault.capacity), aum),
        data_freshness=PublicDataFreshnessOut(
            latest_nav_at=latest_complete_at, nav_status=nav_status
        ),
        close_only=close_only,
        risk_state=risk_state_label,
    )
