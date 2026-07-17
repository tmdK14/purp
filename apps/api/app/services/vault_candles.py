"""OHLC candles for the vault price chart.

Real market candles from Hyperliquid where the coin is listed there; a graceful
fall back to the vault's own recorded tick prices otherwise, so a coin Hyperliquid
does not carry (tokenized equities, pre-IPO names on other venues) still draws a
line rather than an empty chart. Results are cached briefly — candles do not move
faster than the vault ticks, and this keeps a busy detail page off the venue API.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..config import settings
from ..models import PaperVault, PaperVaultSnapshot, StrategyListing

_CACHE_TTL = 120.0
_cache: dict[tuple[str, str, int], tuple[float, dict]] = {}


def _snapshot_fallback(session: Session, vault_id: int, since: datetime) -> list[dict]:
    """Our recorded tick prices shaped as flat OHLC, when no venue candles exist."""
    rows = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == vault_id,
        PaperVaultSnapshot.timestamp >= since,
    ).order_by(PaperVaultSnapshot.timestamp.asc())).all()
    return [
        {"timestamp": r.timestamp, "open": r.price, "high": r.price, "low": r.price, "close": r.price}
        for r in rows if r.price
    ]


async def strategy_candles(
    session: Session, listing: StrategyListing, *, interval: str = "1h", days: int = 7,
) -> dict:
    vault = session.get(PaperVault, listing.paper_vault_id)
    coin = vault.coin if vault else listing.name
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)

    key = (coin, interval, days)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]

    candles: list[dict] = []
    source = "snapshot"
    try:
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
            candles = await HyperliquidAdapter(client).fetch_candles(
                coin, interval, int(since.timestamp() * 1000), int(now.timestamp() * 1000)
            )
        if candles:
            source = "hyperliquid"
    except Exception:  # noqa: BLE001
        candles = []  # venue error is not fatal — fall back below

    if not candles and vault:
        candles = _snapshot_fallback(session, vault.id, since)

    result = {"coin": coin, "interval": interval, "source": source, "candles": candles}
    _cache[key] = (time.time(), result)
    return result
