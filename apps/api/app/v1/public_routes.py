"""Public, unauthenticated marketplace explore endpoint.

``GET /v1/explore/agents`` is the only public list surface for agents/vaults.
It reads ``VaultMarketplaceMetrics`` only -- never recomputes NAV or
performance per request -- so it stays a cheap indexed scan regardless of how
expensive the underlying accounting job is. See
``app/v1/vaults/marketplace_metrics.py`` for the precomputation this endpoint
depends on and ``app/v1/public_cursor.py`` for the opaque keyset cursor.

Every sortable/filterable score here (``trending_score``, ``return_7d``,
``aum``, ``max_drawdown``, ...) lives in a ``PreciseNumeric`` column, which
``app/v1/models.py::PreciseNumeric`` stores as plain TEXT on SQLite to stay
exact -- "no V1 query compares or aggregates these columns in SQL" is the
rule that type documents. A SQL ``ORDER BY``/``WHERE`` on one of them would
therefore sort lexicographically instead of numerically on SQLite (and would
diverge from Postgres behavior even where it "worked"). This endpoint filters
eligibility and every *non*-decimal predicate (mode, market, strategy,
deposits_open, min_track_days, the name/ticker prefix) in SQL, then sorts,
filters by ``max_drawdown``, and paginates entirely in Python once the
decimal values are real ``Decimal`` objects again.

No authentication, no owner wallet, no investor data: every card exposes only
what a logged-out visitor is meant to see. The public developer identity is a
truncated wallet address with an optional display name, never the address
itself.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, cast, or_
from sqlmodel import Session, select

from ..database import get_session
from ..models import StrategyAgent
from .errors import ErrorCode, V1Error
from .models import NavSnapshot, User, Vault, VaultMarketplaceMetrics
from .money import q, qs
from .public_cursor import decode_cursor, encode_cursor
from .schemas import ExploreAgentCardOut, ExploreDeveloperOut, ExplorePageOut


public_router = APIRouter(prefix="/v1", tags=["v1-public"])


# --- sort keys -------------------------------------------------------------

# Each sort key maps to the metrics field it orders by and its direction.
# Every direction is DESC NULLS LAST except `drawdown`, which is explicitly
# ascending (lowest drawdown first) per the marketplace contract. `newest`
# sorts by StrategyAgent.created_at, which is never NULL.
_SORT_FIELDS: dict[str, tuple[str, Literal["asc", "desc"]]] = {
    "trending": ("trending_score", "desc"),
    "risk_adjusted": ("risk_adjusted_score", "desc"),
    "return_7d": ("return_7d", "desc"),
    "return_30d": ("return_30d", "desc"),
    "aum": ("aum", "desc"),
    "drawdown": ("max_drawdown", "asc"),
    "newest": ("__created_at__", "desc"),
}

_SPARKLINE_LIMIT = 32

# Public mode names differ from the internal vault mode: `restricted_live`
# reads as `live` on every public surface, and never leaks the internal name.
_MODE_PUBLIC_TO_INTERNAL = {"paper": "paper", "shadow": "shadow", "live": "restricted_live"}
_MODE_INTERNAL_TO_PUBLIC = {"paper": "paper", "shadow": "shadow", "restricted_live": "live"}


def _sort_value(sort: str, metrics: VaultMarketplaceMetrics, agent: StrategyAgent):
    field, _direction = _SORT_FIELDS[sort]
    if field == "__created_at__":
        return agent.created_at
    return getattr(metrics, field)


def _encode_sort_value(sort: str, value) -> str | None:
    if value is None:
        return None
    if sort == "newest":
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return qs(value)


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
        return Decimal(raw)
    except InvalidOperation as error:
        raise V1Error(422, ErrorCode.CURSOR_INVALID, "cursor value is not a valid decimal") from error


def _comparable(sort: str, value):
    """A value ``newest``'s datetimes and every other sort's Decimals can both compare against."""
    if value is None:
        return None
    if sort == "newest":
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return value


def _sort_key(sort: str, direction: Literal["asc", "desc"], row) -> tuple:
    """Python sort key: NULLS LAST always; value direction per ``sort``; vault_id DESC tie-break."""
    metrics, agent, _vault = row
    value = _comparable(sort, _sort_value(sort, metrics, agent))
    if value is None:
        return (1, 0, -metrics.vault_id)
    ordered = -value if direction == "desc" else value
    return (0, ordered, -metrics.vault_id)


def _after_cursor(sort: str, direction: Literal["asc", "desc"], row, *, cursor_value, cursor_id: int) -> bool:
    """True when ``row`` comes strictly after the cursor position in traversal order."""
    metrics, agent, _vault = row
    value = _comparable(sort, _sort_value(sort, metrics, agent))
    vault_id = metrics.vault_id
    if cursor_value is None:
        # The previous page ended inside the NULLS-LAST block: only the rest
        # of that block remains.
        return value is None and vault_id < cursor_id
    if value is None:
        return True  # NULLs always sort after any non-null cursor value.
    if value == cursor_value:
        return vault_id < cursor_id
    if direction == "desc":
        return value < cursor_value
    return value > cursor_value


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


def _developer_out(agent: StrategyAgent, users_by_id: dict[int, User]) -> ExploreDeveloperOut:
    user = users_by_id.get(agent.owner_user_id) if agent.owner_user_id is not None else None
    if user is not None and user.display_name:
        return ExploreDeveloperOut(id=user.id, display_name=user.display_name)
    return ExploreDeveloperOut(
        id=agent.owner_user_id, display_name=_truncate_address(agent.owner_address)
    )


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

    # Every predicate here is on a plain string/int/bool/JSON column -- never
    # a PreciseNumeric one -- so SQL WHERE stays safe on both SQLite and
    # Postgres. Eligibility mirrors marketplace_metrics.refresh_marketplace_metrics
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
            cast(VaultMarketplaceMetrics.markets, String).like(f'%"{market}"%')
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
        needle = q_.lower()
        statement = statement.where(
            or_(
                StrategyAgent.name.ilike(f"{needle}%"),
                StrategyAgent.ticker.ilike(f"{needle}%"),
            )
        )

    # One query: every eligible, non-decimal-filtered row. The precomputed
    # metrics table is small (published agents only), so sorting/filtering
    # the decimal fields in Python here is the "cheap indexed scan" the
    # module docstring promises, not a departure from it.
    rows = session.exec(statement).all()

    if max_drawdown_threshold is not None:
        rows = [
            row for row in rows
            if row[0].max_drawdown is not None and row[0].max_drawdown >= max_drawdown_threshold
        ]

    _field, direction = _SORT_FIELDS[sort]
    rows = sorted(rows, key=lambda row: _sort_key(sort, direction, row))

    if cursor is not None:
        parsed_cursor_value = _decode_sort_value(sort, cursor_value_raw)
        rows = [
            row for row in rows
            if _after_cursor(sort, direction, row, cursor_value=parsed_cursor_value, cursor_id=cursor_id)
        ]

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
        last_value = _sort_value(sort, last_metrics, last_agent)
        next_cursor = encode_cursor(sort, _encode_sort_value(sort, last_value), last_metrics.vault_id)

    return ExplorePageOut(
        items=items, next_cursor=next_cursor, as_of=datetime.now(timezone.utc)
    )
