"""Cached normalized market reads for authenticated custom runtimes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlmodel import Session, select

from ..config import settings
from ..models import MarketSnapshot
from ..services import queries
from .errors import ErrorCode, V1Error
from .models import Vault, VaultRiskLimits
from .runtime_auth import RuntimePrincipal
from .schemas import (
    RuntimeCandle,
    RuntimeMarketDataOut,
    RuntimeMarketDataQuery,
)


MAX_RUNTIME_MARKETS = 20
MAX_CANDLE_ROWS = 500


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


def _load_allowed_markets(
    session: Session, principal: RuntimePrincipal
) -> set[str]:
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
    return {market.strip().upper() for market in limits.allowed_markets}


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


def _candles(
    session: Session, *, market_id: int, limit: int
) -> list[RuntimeCandle]:
    snapshots = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market_id)
        .order_by(MarketSnapshot.timestamp.desc(), MarketSnapshot.id.desc())
        .limit(min(limit, MAX_CANDLE_ROWS, settings.runtime_market_candle_limit))
    ).all()
    candles: list[RuntimeCandle] = []
    for snapshot in reversed(snapshots):
        price = snapshot.mark_price if snapshot.mark_price is not None else snapshot.last_price
        price_string = _decimal(price)
        if price_string is None:
            continue
        candles.append(
            RuntimeCandle(
                timestamp=_as_utc(snapshot.timestamp),
                open=price_string,
                high=price_string,
                low=price_string,
                close=price_string,
                volume=_decimal(snapshot.volume_24h) or "0",
            )
        )
    return candles


def read_runtime_market_data(
    session: Session,
    principal: RuntimePrincipal,
    query: RuntimeMarketDataQuery,
) -> list[RuntimeMarketDataOut]:
    requested = _requested_markets(query.markets)
    allowed = _load_allowed_markets(session, principal)
    for market in requested:
        if market not in allowed:
            raise V1Error(
                422,
                ErrorCode.UNSUPPORTED_MARKET,
                "Market is not allowed for this runtime",
                {"market": market},
            )

    rows = queries.get_rows(session)
    cache_age = queries.cache_age_seconds() or 0.0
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
        candles = _candles(session, market_id=int(row["db_id"]), limit=query.limit)
        if not candles:
            raise V1Error(
                409,
                ErrorCode.MARKET_UNAVAILABLE,
                "Allowed market candle data is unavailable",
                {"market": market},
            )
        output.append(
            RuntimeMarketDataOut(
                market=market,
                timeframe=query.timeframe,
                candles=candles,
                mark_price=_decimal(row.get("price")),
                bid=_decimal(row.get("best_bid")),
                ask=_decimal(row.get("best_ask")),
                spread_bps=_decimal(row.get("spread_bps")),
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
