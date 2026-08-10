"""Cached normalized market reads for authenticated custom runtimes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlmodel import Session, select

from ..config import settings
from ..services import queries
from .errors import ErrorCode, V1Error
from .models import Vault, VaultRiskLimits
from .runtime_auth import RuntimePrincipal
from .schemas import (
    MAX_ALLOWED_MARKET_LENGTH,
    MAX_ALLOWED_MARKETS,
    RuntimeMarketDataOut,
    RuntimeMarketDataQuery,
)


MAX_RUNTIME_MARKETS = 20


def _decimal(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    return format(Decimal(str(value)), "f")


def _as_utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _requested_markets(raw: str) -> list[str]:
    requested = [part.strip().upper() for part in raw.split(",") if part.strip()]
    if not requested or len(requested) > MAX_RUNTIME_MARKETS:
        raise V1Error(
            422,
            ErrorCode.UNSUPPORTED_MARKET,
            "Requested market count is unsupported",
            {"maximum_markets": MAX_RUNTIME_MARKETS},
        )
    return list(dict.fromkeys(requested))


def load_allowed_markets(
    session: Session, principal: RuntimePrincipal
) -> set[str]:
    """Vault-configured market allow-list for a runtime principal (fail-closed).

    This is the single source of truth for market eligibility shared by the
    market-data path and the non-submitting proposal path: an empty vault
    allow-list is **deny-all** (not "unconfigured"), and a missing
    ``VaultRiskLimits`` row fails closed with ``DEPLOYMENT_UNAVAILABLE``. Both
    paths call this exact function so they can never disagree.
    """
    limits = session.exec(
        select(VaultRiskLimits)
        .join(Vault, VaultRiskLimits.vault_id == Vault.id)
        .where(Vault.agent_id == principal.agent_id)
    ).one_or_none()
    if limits is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime market permissions are unavailable",
        )
    normalized = sorted(
        {
            market.strip().upper()
            for market in limits.allowed_markets
            if isinstance(market, str)
            and market.strip()
            and len(market.strip()) <= MAX_ALLOWED_MARKET_LENGTH
        }
    )
    return set(normalized[:MAX_ALLOWED_MARKETS])


def _classify_freshness(
    row: dict[str, Any], *, market: str, cache_age_seconds: float
) -> tuple[int, str]:
    raw_age = row.get("age_seconds")
    if raw_age is None:
        raise V1Error(
            409,
            ErrorCode.MARKET_UNAVAILABLE,
            "Market timestamp is unavailable",
            {"market": market},
        )
    age = max(0, int(float(raw_age) + max(0.0, cache_age_seconds)))
    stale_after = max(120.0, settings.collect_interval_seconds * 2.5)
    if row.get("stale") or age > stale_after:
        return age, "stale"
    if age > max(1, settings.collect_interval_seconds):
        return age, "aging"
    return age, "fresh"


def _cached_market(rows: list[dict[str, Any]], market: str) -> dict[str, Any] | None:
    candidates = [
        row
        for row in rows
        if str(row.get("symbol", "")).upper() == market
        or str(row.get("market_id", "")).upper() == market
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda row: (
            float("inf") if row.get("age_seconds") is None else float(row["age_seconds"]),
            str(row.get("venue_slug", "")),
        ),
    )


def _timestamp(row: dict[str, Any], age: int) -> datetime:
    value = row.get("timestamp")
    if isinstance(value, datetime):
        return _as_utc(value)
    return datetime.now(timezone.utc) - timedelta(seconds=age)


def _fresh_quotes(
    row: dict[str, Any], *, cache_age_seconds: float
) -> tuple[str | None, str | None, str | None]:
    """Return top-of-book only while its own normalized timestamp is usable."""
    timestamp = row.get("orderbook_timestamp")
    raw_age = row.get("orderbook_age_seconds")
    if not isinstance(timestamp, datetime) or raw_age is None:
        return None, None, None
    age = max(0.0, float(raw_age)) + max(0.0, cache_age_seconds)
    stale_after = max(120.0, settings.collect_interval_seconds * 2.5)
    if age > stale_after:
        return None, None, None
    return (
        _decimal(row.get("best_bid")),
        _decimal(row.get("best_ask")),
        _decimal(row.get("spread_bps")),
    )


def read_runtime_market_data(
    session: Session,
    principal: RuntimePrincipal,
    query: RuntimeMarketDataQuery,
) -> list[RuntimeMarketDataOut]:
    requested = _requested_markets(query.markets)
    allowed = load_allowed_markets(session, principal)
    for market in requested:
        if market not in allowed:
            raise V1Error(
                422,
                ErrorCode.UNSUPPORTED_MARKET,
                "Market is not allowed for this runtime",
                {"market": market},
            )

    cache_snapshot = queries.get_rows_snapshot(session)
    rows = cache_snapshot.rows
    cache_age = cache_snapshot.age_seconds
    selected: list[tuple[str, dict[str, Any], int, str]] = []
    for market in requested:
        row = _cached_market(rows, market)
        if row is None:
            raise V1Error(
                409,
                ErrorCode.MARKET_UNAVAILABLE,
                "Allowed market data is unavailable",
                {"market": market},
            )
        age, freshness = _classify_freshness(
            row, market=market, cache_age_seconds=cache_age
        )
        if freshness == "stale":
            raise V1Error(
                409,
                ErrorCode.MARKET_STALE,
                "Allowed market data is stale",
                {"market": market, "freshness": "stale", "freshness_seconds": age},
            )
        selected.append((market, row, age, freshness))

    output: list[RuntimeMarketDataOut] = []
    for market, row, age, freshness in selected:
        bid, ask, spread_bps = _fresh_quotes(row, cache_age_seconds=cache_age)
        output.append(
            RuntimeMarketDataOut(
                market=market,
                timeframe=query.timeframe,
                # MarketSnapshot stores sampled prices and rolling 24-hour
                # volume, not interval OHLCV. Returning an empty series is the
                # only honest candle representation until an interval store exists.
                candles=[],
                mark_price=_decimal(row.get("price")),
                bid=bid,
                ask=ask,
                spread_bps=spread_bps,
                recent_volume=_decimal(row.get("volume_24h")),
                funding_rate=_decimal(row.get("funding_rate")),
                open_interest=_decimal(row.get("open_interest")),
                price_change_pct=_decimal(row.get("price_change_24h")),
                timestamp=_timestamp(row, age),
                source=str(row.get("venue_slug") or row.get("venue") or "normalized-cache"),
                freshness_seconds=age,
                freshness=freshness,
            )
        )
    return output
