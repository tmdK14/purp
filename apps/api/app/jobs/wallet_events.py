"""Low-latency Hyperliquid wallet-fill stream with REST reconciliation.

Hyperliquid permits ten unique users across user-specific WebSocket subscriptions
per IP. Purp therefore rotates batches no larger than that documented ceiling.
Every event uses the same immutable fill/episode contract as the slower REST pass;
deduplication makes reconnect snapshots and periodic reconciliation harmless.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone

import httpx
import websockets
from sqlalchemy import func
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter, normalize_wallet_fill
from ..config import settings
from ..database import engine
from ..models import PaperVaultSnapshot, TrackedWallet, WalletFillEvent
from ..services.queries import get_rows
from ..services.vault_selection import execution_cost_bps, route_venue
from ..services.wallet_episodes import record_wallet_fills
from ..v1.observability.logging import get_logger, log_event

_log = get_logger(__name__)
from ..services.wallet_store import (
    eligible_cohort_positions, record_observation, refresh_wallet_score,
    tick_paper_vault,
)
from .wallet_intelligence import maintain_default_cohort, sync_vault_universe


WS_URL = "wss://api.hyperliquid.xyz/ws"


def _active_wallets() -> list[tuple[int, str]]:
    with Session(engine) as session:
        return [
            (wallet.id, wallet.address)
            for wallet in session.exec(
                select(TrackedWallet)
                .where(
                    TrackedWallet.venue_slug == "hyperliquid",
                    TrackedWallet.is_active == True,  # noqa: E712
                )
                .order_by(TrackedWallet.id.asc())
            ).all()
        ]


async def _process_fill_batch(
    adapter: HyperliquidAdapter,
    address: str,
    raw_fills: list[dict],
    mids: dict[str, float],
) -> int:
    fills = [normalize_wallet_fill(fill) for fill in raw_fills]
    fills = [fill for fill in fills if fill["price"] > 0 and fill["size"] > 0]
    if not fills:
        return 0
    ingested_at = datetime.now(timezone.utc)
    with Session(engine) as session:
        wallet = session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "hyperliquid",
            TrackedWallet.address == address.lower(),
        )).first()
        if wallet is None:
            return 0
        added = record_wallet_fills(
            session, wallet, fills, observed_prices=mids, ingested_at=ingested_at,
            execution_cost_bps=settings.wallet_copy_execution_cost_bps,
        )
    if not added:
        return 0

    # A fill changes the source state now; refresh that wallet immediately rather
    # than waiting for the 30-minute reconciliation pass.
    state = await adapter.fetch_wallet_state(address)
    if state["account_value_usd"] <= 0:
        return added
    with Session(engine) as session:
        wallet = session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "hyperliquid",
            TrackedWallet.address == address.lower(),
        )).first()
        latest_source = {
            coin: ts for coin, ts in session.exec(
                select(WalletFillEvent.coin, func.max(WalletFillEvent.source_event_at))
                .where(WalletFillEvent.wallet_id == wallet.id)
                .group_by(WalletFillEvent.coin)
            ).all()
        }
        for position in state["positions"]:
            position["source_event_at"] = latest_source.get(position["coin"])
        state.update(venue_slug="hyperliquid", observed_at=ingested_at)
        wallet = record_observation(session, state)
        refresh_wallet_score(session, wallet, settings.wallet_min_observations)

        cohort = maintain_default_cohort(session)
        rows = get_rows(session)
        vaults, _ = sync_vault_universe(session, cohort, rows)
        coverage = eligible_cohort_positions(session, cohort)
        for vault in vaults:
            latest_tick = session.exec(select(PaperVaultSnapshot).where(
                PaperVaultSnapshot.vault_id == vault.id
            ).order_by(PaperVaultSnapshot.timestamp.desc())).first()
            if latest_tick is not None:
                latest_ts = latest_tick.timestamp
                if latest_ts.tzinfo is None:
                    latest_ts = latest_ts.replace(tzinfo=timezone.utc)
                if (
                    ingested_at - latest_ts
                ).total_seconds() < max(0, settings.wallet_event_tick_min_seconds):
                    continue
            row = route_venue(rows, vault.coin)
            if row is None:
                continue
            tick_paper_vault(
                session, vault, float(row["price"]), observed_at=ingested_at,
                annualized_funding=row.get("annualized_funding"),
                execution_cost_bps=execution_cost_bps(row) or 0.0,
                positions=coverage.get(vault.coin, []),
            )
    return added


async def _stream_cycle() -> int:
    wallets = _active_wallets()
    if not wallets:
        await asyncio.sleep(10)
        return 0
    batch_size = max(1, min(10, settings.wallet_event_stream_max_users))
    rotate_seconds = max(10, settings.wallet_event_stream_rotate_seconds)
    recorded = 0
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        adapter = HyperliquidAdapter(client)
        async with websockets.connect(
            WS_URL, ping_interval=20, ping_timeout=20, close_timeout=5,
            max_size=8 * 1024 * 1024,
        ) as socket:
            await socket.send(json.dumps({
                "method": "subscribe", "subscription": {"type": "allMids"},
            }))
            mids: dict[str, float] = {}
            warm_until = time.monotonic() + 10
            while time.monotonic() < warm_until and not mids:
                message = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
                if message.get("channel") == "allMids":
                    raw_mids = (message.get("data") or {}).get("mids") or {}
                    mids = {str(coin).upper(): float(price) for coin, price in raw_mids.items()}

            for offset in range(0, len(wallets), batch_size):
                batch = wallets[offset:offset + batch_size]
                for _, address in batch:
                    await socket.send(json.dumps({
                        "method": "subscribe",
                        "subscription": {
                            "type": "userFills", "user": address,
                            "aggregateByTime": False,
                        },
                    }))
                rotate_at = time.monotonic() + rotate_seconds
                while time.monotonic() < rotate_at:
                    timeout = min(5.0, max(0.1, rotate_at - time.monotonic()))
                    try:
                        message = json.loads(await asyncio.wait_for(socket.recv(), timeout=timeout))
                    except asyncio.TimeoutError:
                        continue
                    channel = message.get("channel")
                    data = message.get("data") or {}
                    if channel == "allMids":
                        raw_mids = data.get("mids") or {}
                        mids = {str(coin).upper(): float(price) for coin, price in raw_mids.items()}
                    elif channel == "userFills":
                        recorded += await _process_fill_batch(
                            adapter, str(data.get("user") or ""), data.get("fills") or [], mids
                        )
                for _, address in batch:
                    await socket.send(json.dumps({
                        "method": "unsubscribe",
                        "subscription": {
                            "type": "userFills", "user": address,
                            "aggregateByTime": False,
                        },
                    }))
                await asyncio.sleep(0.25)
    return recorded


async def wallet_event_stream_loop() -> None:
    """Reconnect forever; the REST collector remains authoritative recovery."""
    while True:
        try:
            recorded = await _stream_cycle()
            if recorded:
                log_event(
                    _log, "INFO", "job.wallet_events.recorded",
                    "wallet fill events recorded",
                    job="wallet_events", result="success", recorded=recorded,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "ERROR", "job.wallet_events.reconnecting",
                "reconnecting after stream error",
                job="wallet_events", result="failure", error_code=type(exc).__name__,
            )
            await asyncio.sleep(2)
