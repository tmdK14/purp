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
direction (every sort key, including ``drawdown``, sorts descending on its
rank -- for ``drawdown`` this means closest-to-zero/least-severe first, since
``max_drawdown`` is always <= 0 and the product sort is "Lowest drawdown"),
via a ``CASE WHEN rank IS NULL THEN 1 ELSE 0 END`` ordering
prefix -- portable across SQLite (which has no ``NULLS LAST``) and
PostgreSQL. ``newest`` is the one sort key that isn't a rank at all: it
orders directly on ``StrategyAgent.created_at``, which is never NULL and has
no PreciseNumeric precision problem.

No authentication, no owner wallet, no investor data: every card exposes only
what a logged-out visitor is meant to see. The public developer identity is a
truncated wallet address with an optional display name, never the address
itself.

An agent an admin has marked "performance under review" (Task 12,
``StrategyAgent.performance_under_review_at``) is never removed from this
public surface. ``ExplorePageOut`` carries two lists: ``items``, the ranked,
keyset-paginated set (never includes a reviewed agent, so a review mark can
never corrupt keyset pagination for everyone else), and ``under_review``, an
unranked list of matching-filter agents currently under review -- each card
in either list carries ``under_review``/``under_review_since``, and no card
ever carries a rank/position value at all. Any leaderboard/featured/
top-performer calculation is drawn only from the ranked-eligible catalog, so
a reviewed agent never contributes to those. ``explore_stats_endpoint``'s
four aggregates, by contrast, are marketplace-wide CENSUS totals (how big
the marketplace is), not a ranking -- a reviewed agent's real deposited
capital is still counted there, since the review mark never disables
deposits. A reviewed agent stays reachable by name/ticker search (both lists
honor the same ``q``/filters) and by ``GET /v1/public/agents/{agent_id}``.
The private incident reason recorded by the mark control is never exposed on
any public surface -- only ``performance_under_review_at`` itself (a
timestamp) ever reaches a public projection.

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

import json
from collections import defaultdict
from dataclasses import dataclass, field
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
    AgentVersion,
    FeeAccrual,
    Fill,
    NavSnapshot,
    Order,
    Position,
    RiskDecision,
    TradeIntent,
    User,
    V1AgentDecision,
    Vault,
    VaultAccount,
    VaultMarketplaceMetrics,
    VaultRiskState,
)
from .money import add, decimal_to_rank, div, q, qs, sub
from .public_cache import public_cache_headers
from .public_cursor import decode_cursor, encode_cursor
from .schemas import (
    DeveloperArchivedAgentOut,
    DeveloperCardOut,
    DeveloperPageOut,
    DeveloperProfileOut,
    ExploreAgentCardOut,
    ExploreDeveloperOut,
    ExplorePageOut,
    ExploreStatsOut,
    NavPointOut,
    NavSeriesOut,
    PublicAgentDetailOut,
    PublicAgentRefOut,
    PublicDataFreshnessOut,
    PublicDecisionIntentOut,
    PublicDecisionOut,
    PublicDecisionPageOut,
    PublicDeveloperRefOut,
    PublicPositionOut,
    PublicPositionPageOut,
    PublicRiskSummaryOut,
    PublicTradeOut,
    PublicTradePageOut,
    PublicVersionOut,
    PublicVersionPageOut,
    VaultPerformanceOut,
)
from .vaults.nav import compute_nav
from .vaults.public_projection import public_vault_out
from .vaults.returns import compute_performance
from .vaults.runtime_status import latest_deployment, runtime_status_from_deployment


# Task A7: every route on this router is an unauthenticated marketplace GET,
# so the standard short-TTL public cache headers apply router-wide -- a new
# route added below inherits it automatically, it can't be forgotten
# per-endpoint. See app/v1/public_cache.py for what it sets and why error
# responses (raised via V1Error) are deliberately left uncached.
public_router = APIRouter(
    prefix="/v1", tags=["v1-public"], dependencies=[Depends(public_cache_headers())]
)


# --- sort keys -------------------------------------------------------------

# Each sort key maps to the column it orders by (an int64 `*_rank` column for
# every Decimal metric, or `StrategyAgent.created_at` for `newest`), its
# direction, and whether NULLs are possible on that column. Every direction
# is DESC NULLS LAST, including `drawdown`: `max_drawdown` (and therefore
# `drawdown_rank`) is always <= 0 -- zero for no observed drawdown, more
# negative the deeper the drawdown -- so descending on `drawdown_rank` puts
# the value closest to zero (least severe) first, matching the product sort
# "Lowest drawdown" per the marketplace contract. NULLs still sort last.
_SORT_FIELDS: dict[str, tuple[object, Literal["asc", "desc"], bool]] = {
    "trending": (VaultMarketplaceMetrics.trending_rank, "desc", True),
    "risk_adjusted": (VaultMarketplaceMetrics.risk_adjusted_rank, "desc", True),
    "return_7d": (VaultMarketplaceMetrics.return_7d_rank, "desc", True),
    "return_30d": (VaultMarketplaceMetrics.return_30d_rank, "desc", True),
    "aum": (VaultMarketplaceMetrics.aum_rank, "desc", True),
    "drawdown": (VaultMarketplaceMetrics.drawdown_rank, "desc", True),
    "newest": (StrategyAgent.created_at, "desc", False),
}

_SPARKLINE_LIMIT = 32

# Public mode names differ from the internal vault mode: `restricted_live`
# reads as `live` on every public surface, and never leaks the internal name.
# Paper and shadow were removed from the accepted vocabulary; `restricted_live`
# is the only internal mode, `live` its only public spelling.
_MODE_PUBLIC_TO_INTERNAL = {"live": "restricted_live"}
_MODE_INTERNAL_TO_PUBLIC = {"restricted_live": "live"}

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
    mode: Literal["live"] | None = Query(default=None),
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

    # Eligibility mirrors marketplace_metrics.refresh_marketplace_metrics for
    # every filter below. One exclusion is layered on top of that shared
    # eligibility for the RANKED set only: an agent an admin has marked
    # "performance under review" (Task 12,
    # `StrategyAgent.performance_under_review_at`) never appears in the
    # ranked/keyset-paginated `items` list, never carries a rank/position, and
    # is excluded from leaderboard/featured/top-performer calculations. It
    # remains publicly discoverable -- via search/browse and via
    # `/v1/public/agents/{id}` -- in the separate, unranked `under_review`
    # section below (see the second query further down). `VaultMarketplaceMetrics`
    # keeps being computed/upserted for it exactly as before -- no historical
    # row is ever deleted or skipped, and it stays out of the ranked keyset
    # sequence so keyset pagination for everyone else is never affected by an
    # agent entering or leaving review.
    base_predicates = [
        StrategyAgent.status != "archived",
        StrategyAgent.published_at.is_not(None),
        StrategyAgent.visibility == "public",
    ]

    def _apply_filters(statement):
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
        return statement

    statement = (
        select(VaultMarketplaceMetrics, StrategyAgent, Vault)
        .join(StrategyAgent, StrategyAgent.id == VaultMarketplaceMetrics.agent_id)
        .join(Vault, Vault.id == VaultMarketplaceMetrics.vault_id)
        .where(*base_predicates, StrategyAgent.performance_under_review_at.is_(None))
    )
    statement = _apply_filters(statement)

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

    # Second, separate query: agents matching the SAME request filters that
    # ARE currently marked performance-under-review. This keeps them fully
    # discoverable by browse/search (the owner's binding requirement) while
    # never entering the ranked keyset sequence above -- no `sort`, no
    # `cursor`, and no rank/position value is ever attached to a row here.
    # Ordered on `StrategyAgent.id` purely for stable/deterministic output,
    # never as a ranking signal, and capped at the same page size as the
    # ranked set so an unbounded number of reviewed agents can never turn
    # this into an unbounded per-request load.
    under_review_statement = (
        select(VaultMarketplaceMetrics, StrategyAgent, Vault)
        .join(StrategyAgent, StrategyAgent.id == VaultMarketplaceMetrics.agent_id)
        .join(Vault, Vault.id == VaultMarketplaceMetrics.vault_id)
        .where(*base_predicates, StrategyAgent.performance_under_review_at.is_not(None))
    )
    under_review_statement = _apply_filters(under_review_statement).order_by(
        StrategyAgent.id.asc()
    ).limit(limit)
    under_review_rows = session.exec(under_review_statement).all()

    vault_ids = [metrics.vault_id for metrics, _agent, _vault in page_rows] + [
        metrics.vault_id for metrics, _agent, _vault in under_review_rows
    ]
    sparklines = _batched_daily_closes(session, vault_ids, now=datetime.now(timezone.utc))

    owner_user_ids = sorted(
        {
            agent.owner_user_id
            for _m, agent, _v in (*page_rows, *under_review_rows)
            if agent.owner_user_id is not None
        }
    )
    users_by_id: dict[int, User] = {}
    if owner_user_ids:
        user_rows = session.exec(select(User).where(User.id.in_(owner_user_ids))).all()
        users_by_id = {user.id: user for user in user_rows}

    def _build_card(metrics: VaultMarketplaceMetrics, agent: StrategyAgent, vault: Vault) -> ExploreAgentCardOut:
        return ExploreAgentCardOut(
            agent_id=agent.id,
            vault_id=metrics.vault_id,
            name=agent.name,
            slug=agent.slug,
            ticker=agent.ticker,
            avatar_url=agent.avatar_url,
            developer=_developer_out(agent, users_by_id),
            mode=_MODE_INTERNAL_TO_PUBLIC.get(metrics.mode, "live"),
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
            under_review=agent.performance_under_review_at is not None,
            under_review_since=agent.performance_under_review_at,
        )

    items: list[ExploreAgentCardOut] = [_build_card(*row) for row in page_rows]
    under_review_items: list[ExploreAgentCardOut] = [_build_card(*row) for row in under_review_rows]

    next_cursor: str | None = None
    if has_next and page_rows:
        last_metrics, last_agent, _last_vault = page_rows[-1]
        last_value = _row_sort_value(sort, last_metrics, last_agent)
        next_cursor = encode_cursor(sort, _encode_sort_value(sort, last_value), last_metrics.vault_id)

    return ExplorePageOut(
        items=items,
        next_cursor=next_cursor,
        as_of=datetime.now(timezone.utc),
        under_review=under_review_items,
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
    # mirrors marketplace_metrics.refresh_marketplace_metrics: not archived,
    # published, public. These four figures (agent_count, total_paper_aum,
    # investor_count, trades_24h) are marketplace-wide CENSUS totals -- "how
    # big is the marketplace" -- not a ranking, featured placement, or
    # top-performer calculation, so a reviewed agent (Task 12,
    # ``StrategyAgent.performance_under_review_at``) is intentionally NOT
    # excluded here: it is still a real agent with real deposited capital
    # (a review mark never disables deposits), so dropping it would make
    # marketplace-wide totals shrink even though no capital actually left.
    # Only rank/feature/promotion-oriented figures (the ranked `items` keyset
    # in explore_agents_endpoint, and any future leaderboard/top-performer
    # stat) exclude a reviewed agent -- see the module docstring.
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

    # Plan 7 Phase 2: backend-normalized lifecycle (never inferred client-side).
    from app.trading.domain.lifecycle_mapping import normalize_lifecycle
    from app.trading.models.live_agent import LiveAgent

    _live = session.exec(
        select(LiveAgent).where(LiveAgent.agent_id == agent.id)
    ).first()
    _norm = normalize_lifecycle(
        agent_status=agent.status,
        live_state=(_live.state if _live is not None else None),
    )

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
        lifecycle=_norm.lifecycle,
        execution_enabled=_norm.execution_enabled,
        developer=_public_developer_out(agent, users_by_id),
        mode=_MODE_INTERNAL_TO_PUBLIC.get(vault.mode, "live"),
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
        performance_under_review=agent.performance_under_review_at is not None,
        performance_under_review_since=agent.performance_under_review_at,
    )


# --- Task A5: public agent sub-resources + downsampled performance series ---
#
# Four cursor-paginated sub-resource lists (positions, trades, decisions,
# versions) plus one keyset-free downsampled NAV series. Every list uses the
# same opaque `encode_cursor`/`decode_cursor` keyset machinery as
# `explore_agents_endpoint`, but keyed on (created_at, id) instead of a
# ranked metric -- each sub-resource has exactly one order (newest first),
# so there is no `sort` query parameter and no per-sort column table.
#
# Eligibility for every endpoint here is `_agent_detail_eligible` (agent-keyed)
# or `_agent_by_vault_eligible` (vault-keyed, for performance-series) -- the
# identical not-archived/published/public/has-a-vault guard as the detail
# endpoint above, so a private/unpublished/archived/nonexistent agent (or the
# vault behind one) all 404 the same indistinguishable way.


def _parse_cursor_datetime(raw: str | None) -> datetime:
    if raw is None:
        raise V1Error(422, ErrorCode.CURSOR_INVALID, "cursor value must not be null")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise V1Error(422, ErrorCode.CURSOR_INVALID, "cursor value is not a valid timestamp") from error
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _created_at_keyset_predicate(created_at_col, id_col, cursor_created_at: datetime, cursor_id: int):
    """Rows strictly after ``(cursor_created_at, cursor_id)`` in a DESC, DESC ordering."""
    return or_(
        created_at_col < cursor_created_at,
        and_(created_at_col == cursor_created_at, id_col < cursor_id),
    )


def _liquidation_distance_pct(position: Position) -> str | None:
    if position.liquidation_price is None:
        return None
    mark = q(position.mark_price)
    if mark <= 0:
        return None
    distance = q(sub(q(position.liquidation_price), mark)).copy_abs()
    return qs(q(div(distance, mark)))


def _public_position_out(position: Position) -> PublicPositionOut:
    return PublicPositionOut(
        market=position.market,
        side=position.side,
        size=qs(position.quantity),
        entry_price=qs(position.entry_price),
        mark_price=qs(position.mark_price),
        unrealized_pnl=qs(position.unrealized_pnl),
        leverage=qs(position.leverage),
        liquidation_distance_pct=_liquidation_distance_pct(position),
    )


@public_router.get(
    "/public/agents/{agent_id}/positions",
    response_model=PublicPositionPageOut,
    summary="List a published public agent's open positions (no auth)",
    description=(
        "Currently open positions only, stripped of vault/account "
        "identifiers. Cursor-paginated on (opened_at, id), newest first."
    ),
)
def public_agent_positions_endpoint(
    agent_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    row = _agent_detail_eligible(session, agent_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    _agent, vault = row

    statement = select(Position).where(Position.vault_id == vault.id, Position.status == "open")
    if cursor is not None:
        cursor_raw, cursor_id = decode_cursor(cursor, expected_sort="positions")
        cursor_dt = _parse_cursor_datetime(cursor_raw)
        statement = statement.where(
            _created_at_keyset_predicate(Position.opened_at, Position.id, cursor_dt, cursor_id)
        )
    statement = statement.order_by(Position.opened_at.desc(), Position.id.desc()).limit(limit + 1)
    rows = session.exec(statement).all()

    has_next = len(rows) > limit
    page = rows[:limit]
    next_cursor: str | None = None
    if has_next and page:
        last = page[-1]
        next_cursor = encode_cursor("positions", last.opened_at.isoformat(), last.id)

    return PublicPositionPageOut(
        items=[_public_position_out(p) for p in page], next_cursor=next_cursor
    )


def _public_trade_out(fill: Fill, order: Order) -> PublicTradeOut:
    return PublicTradeOut(
        market=order.market,
        side=order.side,
        size=qs(fill.quantity),
        price=qs(fill.price),
        fee=qs(fill.fee),
        executed_at=fill.filled_at,
    )


@public_router.get(
    "/public/agents/{agent_id}/trades",
    response_model=PublicTradePageOut,
    summary="List a published public agent's fills (no auth)",
    description=(
        "Readiness-test fills are excluded, exactly like the owner fills "
        "endpoint. Cursor-paginated on (created_at, id), newest first."
    ),
)
def public_agent_trades_endpoint(
    agent_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    row = _agent_detail_eligible(session, agent_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    agent, _vault = row

    statement = (
        select(Fill, Order)
        .join(Order, Order.id == Fill.order_id)
        .join(TradeIntent, TradeIntent.id == Order.trade_intent_id)
        .where(Order.agent_id == agent.id, TradeIntent.is_readiness_test.is_(False))
    )
    if cursor is not None:
        cursor_raw, cursor_id = decode_cursor(cursor, expected_sort="trades")
        cursor_dt = _parse_cursor_datetime(cursor_raw)
        statement = statement.where(
            _created_at_keyset_predicate(Fill.created_at, Fill.id, cursor_dt, cursor_id)
        )
    statement = statement.order_by(Fill.created_at.desc(), Fill.id.desc()).limit(limit + 1)
    rows = session.exec(statement).all()

    has_next = len(rows) > limit
    page = rows[:limit]
    next_cursor: str | None = None
    if has_next and page:
        last_fill, _last_order = page[-1]
        next_cursor = encode_cursor("trades", last_fill.created_at.isoformat(), last_fill.id)

    return PublicTradePageOut(
        items=[_public_trade_out(fill, order) for fill, order in page], next_cursor=next_cursor
    )


@public_router.get(
    "/public/agents/{agent_id}/decisions",
    response_model=PublicDecisionPageOut,
    summary="List a published public agent's runtime-reported decisions (no auth)",
    description=(
        "Every decision here is the agent's own self-reported claim -- "
        "`source` is pinned to 'agent_reported'. Joined (via two batched "
        "queries, never a per-row loop) to the linked trade intent and its "
        "risk outcome when one exists. `outcome_pnl` is always null: no "
        "existing linkage connects a runtime decision to realized P&L. "
        "Cursor-paginated on (created_at, id), newest first."
    ),
)
def public_agent_decisions_endpoint(
    agent_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    row = _agent_detail_eligible(session, agent_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    agent, _vault = row

    # Readiness runs write real decision rows (the agent's structural paper
    # probes reason and report like any live run), but they must never
    # surface as public decisions. A decision is only identifiable as a
    # readiness probe through its linked trade intent, so exclude rows whose
    # intent is a readiness row; unlinked decisions (no trade_intent_id) pass
    # through unaffected.
    statement = (
        select(V1AgentDecision)
        .join(TradeIntent, TradeIntent.id == V1AgentDecision.trade_intent_id, isouter=True)
        .where(
            V1AgentDecision.agent_id == agent.id,
            or_(
                V1AgentDecision.trade_intent_id.is_(None),
                TradeIntent.is_readiness_test.is_(False),
            ),
        )
    )
    if cursor is not None:
        cursor_raw, cursor_id = decode_cursor(cursor, expected_sort="decisions")
        cursor_dt = _parse_cursor_datetime(cursor_raw)
        statement = statement.where(
            _created_at_keyset_predicate(V1AgentDecision.created_at, V1AgentDecision.id, cursor_dt, cursor_id)
        )
    statement = statement.order_by(V1AgentDecision.created_at.desc(), V1AgentDecision.id.desc()).limit(
        limit + 1
    )
    rows = session.exec(statement).all()

    has_next = len(rows) > limit
    page = rows[:limit]

    # Two bounded, batched queries across the whole page -- never a
    # per-decision round trip -- to join each decision's linked trade intent
    # and (via the intent) its risk outcome.
    trade_intent_ids = sorted(
        {d.trade_intent_id for d in page if d.trade_intent_id is not None}
    )
    intents_by_id: dict[int, TradeIntent] = {}
    risk_by_intent_id: dict[int, RiskDecision] = {}
    if trade_intent_ids:
        intents_by_id = {
            i.id: i
            for i in session.exec(
                select(TradeIntent).where(
                    TradeIntent.id.in_(trade_intent_ids),
                    TradeIntent.is_readiness_test.is_(False),
                )
            ).all()
        }
        risk_by_intent_id = {
            r.trade_intent_id: r
            for r in session.exec(
                select(RiskDecision).where(RiskDecision.trade_intent_id.in_(trade_intent_ids))
            ).all()
        }

    items: list[PublicDecisionOut] = []
    for decision in page:
        intent_out: PublicDecisionIntentOut | None = None
        risk_outcome: Literal["approved", "rejected"] | None = None
        rejection_reason_code: str | None = None
        if decision.trade_intent_id is not None:
            intent = intents_by_id.get(decision.trade_intent_id)
            if intent is not None:
                intent_out = PublicDecisionIntentOut(
                    market=intent.market,
                    side=intent.side,
                    notional=(
                        qs(intent.requested_notional)
                        if intent.requested_notional is not None
                        else None
                    ),
                )
                risk = risk_by_intent_id.get(intent.id)
                if risk is not None:
                    risk_outcome = risk.decision
                    if risk.decision == "rejected":
                        rejection_reason_code = risk.reason_code
        items.append(
            PublicDecisionOut(
                id=decision.id,
                created_at=decision.created_at,
                source="agent_reported",
                summary=decision.summary,
                evidence=[
                    json.dumps(entry, sort_keys=True, separators=(",", ":"))
                    for entry in decision.evidence
                ],
                confidence=qs(decision.confidence) if decision.confidence is not None else None,
                intent=intent_out,
                risk_outcome=risk_outcome,
                rejection_reason_code=rejection_reason_code,
                outcome_pnl=None,
            )
        )

    next_cursor: str | None = None
    if has_next and page:
        last = page[-1]
        next_cursor = encode_cursor("decisions", last.created_at.isoformat(), last.id)

    return PublicDecisionPageOut(items=items, next_cursor=next_cursor)


@public_router.get(
    "/public/agents/{agent_id}/versions",
    response_model=PublicVersionPageOut,
    summary="List a published public agent's versions (no auth)",
    description=(
        "No strategy_config, system_prompt, or other build internals -- "
        "only the version number, activation time, and changelog. "
        "Cursor-paginated on (created_at, id), newest first."
    ),
)
def public_agent_versions_endpoint(
    agent_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    row = _agent_detail_eligible(session, agent_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    agent, _vault = row

    statement = select(AgentVersion).where(AgentVersion.agent_id == agent.id)
    if cursor is not None:
        cursor_raw, cursor_id = decode_cursor(cursor, expected_sort="versions")
        cursor_dt = _parse_cursor_datetime(cursor_raw)
        statement = statement.where(
            _created_at_keyset_predicate(AgentVersion.created_at, AgentVersion.id, cursor_dt, cursor_id)
        )
    statement = statement.order_by(AgentVersion.created_at.desc(), AgentVersion.id.desc()).limit(
        limit + 1
    )
    rows = session.exec(statement).all()

    has_next = len(rows) > limit
    page = rows[:limit]
    next_cursor: str | None = None
    if has_next and page:
        last = page[-1]
        next_cursor = encode_cursor("versions", last.created_at.isoformat(), last.id)

    return PublicVersionPageOut(
        items=[
            PublicVersionOut(version=v.version_number, activated_at=v.activated_at, changelog=v.changelog)
            for v in page
        ],
        next_cursor=next_cursor,
    )


# --- performance-series: downsampled NAV, keyed by vault_id -----------------

_PERFORMANCE_SERIES_CAP = 400
_PERFORMANCE_RANGE_DELTAS: dict[str, timedelta] = {
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}


def _agent_by_vault_eligible(session: Session, vault_id: int) -> tuple[StrategyAgent, Vault] | None:
    """The (agent, vault) pair for ``vault_id`` iff its agent is publicly visible.

    Applies the exact same eligibility guard as ``_agent_detail_eligible``,
    just entered from the vault side -- this endpoint is keyed by vault_id,
    but a vault behind a private/unpublished/archived agent must 404 the same
    indistinguishable way.
    """
    return session.exec(
        select(StrategyAgent, Vault)
        .join(Vault, Vault.id == StrategyAgent.vault_id)
        .where(
            Vault.id == vault_id,
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
    ).first()


def _bucket_floor(ts: datetime, interval: str) -> datetime:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if interval == "hour":
        return ts.replace(minute=0, second=0, microsecond=0)
    return ts.replace(hour=0, minute=0, second=0, microsecond=0)


def _bucket_key(ts: datetime, interval: str) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.strftime("%Y-%m-%dT%H") if interval == "hour" else ts.strftime("%Y-%m-%d")


def _bucket_starts(start: datetime, end: datetime, interval: str) -> list[datetime]:
    step = timedelta(hours=1) if interval == "hour" else timedelta(days=1)
    cursor = _bucket_floor(start, interval)
    end_bucket = _bucket_floor(end, interval)
    buckets: list[datetime] = []
    while cursor <= end_bucket:
        buckets.append(cursor)
        cursor += step
    return buckets or [end_bucket]


@public_router.get(
    "/public/vaults/{vault_id}/performance-series",
    response_model=NavSeriesOut,
    summary="Read a published public agent's downsampled NAV performance series (no auth)",
    description=(
        "One bucket per interval across the requested range, newest bucket "
        "last. A bucket with no recorded NAV snapshot is an explicit "
        "status='unavailable' gap point -- it is never interpolated from a "
        "neighboring bucket. Hard-capped at 400 points: `interval=hour` is "
        "forced to `day` whenever the requested range would otherwise exceed "
        "the cap (always true for `range=all` on a sufficiently old vault, "
        "and also true for wide fixed ranges at hourly granularity)."
    ),
)
def public_vault_performance_series_endpoint(
    vault_id: int,
    range: Literal["7d", "30d", "90d", "all"] = Query(default="30d"),
    interval: Literal["hour", "day"] = Query(default="day"),
    session: Session = Depends(get_session),
):
    row = _agent_by_vault_eligible(session, vault_id)
    if row is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "Agent not found")
    _agent, vault = row
    now = datetime.now(timezone.utc)

    if range == "all":
        start = vault.created_at
    else:
        start = now - _PERFORMANCE_RANGE_DELTAS[range]
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if start > now:
        start = now

    effective_interval = interval
    buckets = _bucket_starts(start, now, effective_interval)
    if effective_interval == "hour" and len(buckets) > _PERFORMANCE_SERIES_CAP:
        effective_interval = "day"
        buckets = _bucket_starts(start, now, effective_interval)
    if len(buckets) > _PERFORMANCE_SERIES_CAP:
        buckets = buckets[-_PERFORMANCE_SERIES_CAP:]

    rows = session.exec(
        select(NavSnapshot)
        .where(
            NavSnapshot.vault_id == vault.id,
            NavSnapshot.timestamp >= start,
            NavSnapshot.timestamp <= now,
        )
        .order_by(NavSnapshot.id)
    ).all()

    # Last snapshot per bucket wins -- the same "last observation in the
    # bucket" downsampling `vault_nav_series_endpoint` uses, just against a
    # full expected bucket list instead of only the buckets that have data,
    # so a bucket with zero snapshots surfaces as an explicit gap below
    # rather than silently disappearing from the series.
    by_bucket: dict[str, NavSnapshot] = {}
    for snap_row in rows:
        by_bucket[_bucket_key(snap_row.timestamp, effective_interval)] = snap_row

    points: list[NavPointOut] = []
    for bucket_start in buckets:
        snap_row = by_bucket.get(_bucket_key(bucket_start, effective_interval))
        if snap_row is not None:
            points.append(
                NavPointOut(
                    timestamp=snap_row.timestamp,
                    share_price=qs(snap_row.share_price),
                    net_assets=qs(snap_row.net_assets),
                    status=snap_row.status,
                )
            )
        else:
            # A true gap: never carried forward from a neighboring bucket,
            # never fabricated -- status alone conveys "no data", and the
            # zero value mirrors how an unavailable NavSnapshot row itself
            # is already recorded (see vaults/nav.py::write_nav_snapshot).
            points.append(
                NavPointOut(
                    timestamp=bucket_start,
                    share_price=qs(Decimal(0)),
                    net_assets=qs(Decimal(0)),
                    status="unavailable",
                )
            )

    return NavSeriesOut(vault_id=vault.id, interval=effective_interval, points=points)


# --- Task A6: public developer directory -------------------------------------
#
# "Public agents" here means published_at set + visibility='public' --
# identical to explore_agents_endpoint's eligibility, except archived agents
# are *not* excluded: they still count toward agent_count/track_record and
# still appear (separately, in the developer profile's archived_agents list),
# they just cannot appear in /v1/explore/agents or contribute to
# combined_paper_aum (VaultMarketplaceMetrics has no row for an archived
# vault -- see marketplace_metrics.py). A private or unpublished agent, and
# any agent with no owner_user_id, never contributes to any developer's
# aggregate -- there is no public developer identity behind either.
#
# Every aggregate is computed in Python over a handful of narrow, bounded
# queries -- the same "aggregate SELECT, sum in Python" pattern
# explore_stats_endpoint (Task A3) uses for total_paper_aum -- rather than
# one query per developer. `combined_paper_aum` and `simulated_fees_earned`
# are PreciseNumeric-backed values that must never be summed in SQL on
# SQLite for the same TEXT-affinity reason documented at the top of this
# module.


@dataclass
class _DeveloperAgg:
    id: int
    agent_ids: list[int] = field(default_factory=list)
    active_agent_ids: list[int] = field(default_factory=list)
    archived_count: int = 0
    oldest_vault_created_at: datetime | None = None
    combined_paper_aum: Decimal | None = None
    simulated_fees_earned: Decimal = _ZERO


def _developer_aggregates(
    session: Session, *, owner_user_ids: list[int] | None
) -> dict[int, _DeveloperAgg]:
    """Aggregate every public agent, grouped by owning developer.

    Three bounded queries, independent of developer/catalog size: (1) every
    public agent (active or archived) joined to its vault's created_at, (2)
    marketplace metrics for the active subset's vaults (for
    combined_paper_aum), (3) settled/reversal fee-ledger rows for every
    agent found in (1) (for simulated_fees_earned). Passing
    ``owner_user_ids`` narrows query (1) to one developer for the profile
    endpoint; ``None`` aggregates the whole directory for the list endpoint.
    """
    statement = (
        select(
            StrategyAgent.id,
            StrategyAgent.owner_user_id,
            StrategyAgent.status,
            Vault.id,
            Vault.created_at,
        )
        .join(Vault, Vault.id == StrategyAgent.vault_id)
        .where(
            StrategyAgent.owner_user_id.is_not(None),
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
    )
    if owner_user_ids is not None:
        statement = statement.where(StrategyAgent.owner_user_id.in_(owner_user_ids))
    agent_rows = session.exec(statement).all()
    if not agent_rows:
        return {}

    aggs: dict[int, _DeveloperAgg] = {}
    agent_to_owner: dict[int, int] = {}
    active_vault_ids: list[int] = []
    for agent_id, owner_user_id, status, vault_id, vault_created_at in agent_rows:
        created_at = (
            vault_created_at if vault_created_at.tzinfo else vault_created_at.replace(tzinfo=timezone.utc)
        )
        agg = aggs.get(owner_user_id)
        if agg is None:
            agg = _DeveloperAgg(id=owner_user_id, oldest_vault_created_at=created_at)
            aggs[owner_user_id] = agg
        agg.agent_ids.append(agent_id)
        agent_to_owner[agent_id] = owner_user_id
        if created_at < agg.oldest_vault_created_at:
            agg.oldest_vault_created_at = created_at
        if status == "archived":
            agg.archived_count += 1
        else:
            agg.active_agent_ids.append(agent_id)
            active_vault_ids.append(vault_id)

    if active_vault_ids:
        metrics_rows = session.exec(
            select(
                VaultMarketplaceMetrics.agent_id,
                VaultMarketplaceMetrics.aum,
                VaultMarketplaceMetrics.nav_status,
            ).where(VaultMarketplaceMetrics.vault_id.in_(active_vault_ids))
        ).all()
        for agent_id, aum, nav_status in metrics_rows:
            if nav_status != "complete" or aum is None:
                continue
            owner_user_id = agent_to_owner.get(agent_id)
            if owner_user_id is None:
                continue
            agg = aggs[owner_user_id]
            agg.combined_paper_aum = (
                q(aum) if agg.combined_paper_aum is None else add(agg.combined_paper_aum, aum)
            )

    all_agent_ids = list(agent_to_owner)
    if all_agent_ids:
        fee_rows = session.exec(
            select(FeeAccrual.agent_id, FeeAccrual.developer_fee).where(
                FeeAccrual.agent_id.in_(all_agent_ids),
                FeeAccrual.status.in_(("settled", "reversal")),  # type: ignore[attr-defined]
            )
        ).all()
        for agent_id, developer_fee in fee_rows:
            owner_user_id = agent_to_owner.get(agent_id)
            if owner_user_id is None:
                continue
            agg = aggs[owner_user_id]
            agg.simulated_fees_earned = add(agg.simulated_fees_earned, developer_fee)

    return aggs


def _developer_display_name(user: User | None) -> str:
    """Chosen display name, else a truncated wallet address -- never the full address."""
    if user is None:
        return "unknown developer"
    if user.display_name:
        return user.display_name
    return _truncate_address(user.wallet_address)


def _developer_card_out(agg: _DeveloperAgg, display_name: str, *, now: datetime) -> DeveloperCardOut:
    oldest = agg.oldest_vault_created_at or now
    track_record_seconds = max(int((now - oldest).total_seconds()), 0)
    return DeveloperCardOut(
        id=agg.id,
        display_name=display_name,
        agent_count=len(agg.agent_ids),
        active_agent_count=len(agg.active_agent_ids),
        combined_paper_aum=qs(agg.combined_paper_aum) if agg.combined_paper_aum is not None else None,
        track_record_seconds=track_record_seconds,
        simulated_fees_earned=qs(agg.simulated_fees_earned),
    )


def _developer_keyset_after(
    cursor_value: Decimal | None, cursor_id: int, dev_value: Decimal | None, dev_id: int
) -> bool:
    """True iff ``(dev_value, dev_id)`` sorts strictly after the cursor.

    The Python-side mirror of ``_keyset_predicate`` for ``combined_aum desc,
    id desc`` with NULLs sorting last -- necessary because the value being
    paginated on is aggregated in Python, not read off an indexed SQL
    column.
    """
    if cursor_value is None:
        return dev_value is None and dev_id < cursor_id
    if dev_value is None:
        return True
    if dev_value == cursor_value:
        return dev_id < cursor_id
    return dev_value < cursor_value


@public_router.get(
    "/developers",
    response_model=DeveloperPageOut,
    summary="Browse public developers (cursor-paginated, no auth)",
    description=(
        "Aggregated only from each developer's public (published, "
        "visibility='public') agents -- a private or unpublished agent, and "
        "any agent with no owner_user_id, never contributes. Ranked by "
        "combined_paper_aum desc, then id desc; NULLs (no priced active "
        "agent) sort last."
    ),
)
def developers_endpoint(
    limit: int = Query(default=24, ge=1, le=100),
    cursor: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    # Keyset pagination over a live-recomputed aggregate, not a snapshot: every
    # request re-derives combined_paper_aum from current VaultMarketplaceMetrics
    # rows (see _developer_aggregates), so a metrics refresh landing between a
    # page-1 and page-2 fetch can re-rank a developer between the two requests.
    # The cursor only encodes (value, id) from the page-1 response, not a
    # frozen ordering, so this is the same shape of risk explore_agents_endpoint
    # already has for its live-ranked keyset pagination -- accepted rather than
    # solved with a snapshot/materialized ordering. The guarantee this endpoint
    # actually holds under concurrent re-ranking: no error (always 200 with a
    # well-formed page), no duplicate *within* a single page (aggs is a dict
    # keyed by owner_user_id, so one request's ranked list can never contain
    # the same developer twice), and deterministic ordering *per request*
    # (combined_paper_aum desc, NULLs last, id desc is a total order, applied
    # fresh each call). What it does NOT guarantee across two separate
    # requests whose live values drifted in between: a developer can be
    # skipped (its old rank position no longer satisfies the stale cursor
    # predicate) or, less commonly, re-shown. See
    # test_pagination_drift_when_aum_changes_between_page_fetches.
    now = datetime.now(timezone.utc)
    aggs = _developer_aggregates(session, owner_user_ids=None)
    if not aggs:
        return DeveloperPageOut(items=[], next_cursor=None)

    user_ids = sorted(aggs.keys())
    user_rows = session.exec(select(User).where(User.id.in_(user_ids))).all()
    users_by_id = {user.id: user for user in user_rows}

    ranked = sorted(
        aggs.values(),
        key=lambda agg: (
            0 if agg.combined_paper_aum is not None else 1,
            -agg.combined_paper_aum if agg.combined_paper_aum is not None else _ZERO,
            -agg.id,
        ),
    )

    if cursor is not None:
        cursor_raw, cursor_id = decode_cursor(cursor, expected_sort="combined_aum")
        cursor_value = Decimal(cursor_raw) if cursor_raw is not None else None
        ranked = [
            agg
            for agg in ranked
            if _developer_keyset_after(cursor_value, cursor_id, agg.combined_paper_aum, agg.id)
        ]

    has_next = len(ranked) > limit
    page = ranked[:limit]

    items = [
        _developer_card_out(agg, _developer_display_name(users_by_id.get(agg.id)), now=now)
        for agg in page
    ]

    next_cursor: str | None = None
    if has_next and page:
        last = page[-1]
        value = qs(last.combined_paper_aum) if last.combined_paper_aum is not None else None
        next_cursor = encode_cursor("combined_aum", value, last.id)

    return DeveloperPageOut(items=items, next_cursor=next_cursor)


@public_router.get(
    "/developers/{developer_id}",
    response_model=DeveloperProfileOut,
    summary="Read one public developer's profile (no auth)",
    description=(
        "The directory card plus this developer's active public agents (the "
        "same card shape as /v1/explore/agents) and archived public agents. "
        "A developer id with zero public agents 404s the same "
        "indistinguishable way as a nonexistent one -- repository_url is "
        "always null today (no such field exists on any user/agent record)."
    ),
)
def developer_profile_endpoint(developer_id: int, session: Session = Depends(get_session)):
    now = datetime.now(timezone.utc)
    aggs = _developer_aggregates(session, owner_user_ids=[developer_id])
    agg = aggs.get(developer_id)
    if agg is None:
        raise V1Error(404, ErrorCode.DEVELOPER_NOT_FOUND, "Developer not found")

    user = session.get(User, developer_id)
    display_name = _developer_display_name(user)
    card = _developer_card_out(agg, display_name, now=now)
    users_by_id = {developer_id: user} if user is not None else {}

    rows = session.exec(
        select(VaultMarketplaceMetrics, StrategyAgent, Vault)
        .join(StrategyAgent, StrategyAgent.id == VaultMarketplaceMetrics.agent_id)
        .join(Vault, Vault.id == VaultMarketplaceMetrics.vault_id)
        .where(
            StrategyAgent.owner_user_id == developer_id,
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
        .order_by(VaultMarketplaceMetrics.vault_id.desc())
    ).all()

    vault_ids = [metrics.vault_id for metrics, _agent, _vault in rows]
    sparklines = _batched_daily_closes(session, vault_ids, now=now)

    agents = [
        ExploreAgentCardOut(
            agent_id=agent.id,
            vault_id=metrics.vault_id,
            name=agent.name,
            slug=agent.slug,
            ticker=agent.ticker,
            avatar_url=agent.avatar_url,
            developer=_developer_out(agent, users_by_id),
            mode=_MODE_INTERNAL_TO_PUBLIC.get(metrics.mode, "live"),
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
        for metrics, agent, vault in rows
    ]

    archived_rows = session.exec(
        select(StrategyAgent.id, StrategyAgent.name, StrategyAgent.ticker, StrategyAgent.archived_at)
        .where(
            StrategyAgent.owner_user_id == developer_id,
            StrategyAgent.status == "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
        )
        .order_by(StrategyAgent.id.desc())
    ).all()
    archived_agents = [
        DeveloperArchivedAgentOut(id=aid, name=name, ticker=ticker, archived_at=archived_at)
        for aid, name, ticker, archived_at in archived_rows
    ]

    return DeveloperProfileOut(
        id=card.id,
        display_name=card.display_name,
        agent_count=card.agent_count,
        active_agent_count=card.active_agent_count,
        combined_paper_aum=card.combined_paper_aum,
        track_record_seconds=card.track_record_seconds,
        simulated_fees_earned=card.simulated_fees_earned,
        agents=agents,
        archived_agents=archived_agents,
        repository_url=None,
    )
