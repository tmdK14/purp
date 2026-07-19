"""Six-hour Hyperliquid wallet-roster discovery.

The leaderboard is only a candidate source. Purp applies minimum capital,
profitability, recent-performance, and actionability gates here; the existing
forward-observed scoring pipeline remains the authority on whether a discovered
wallet can vote. Roster changes only toggle collection, and historical
observations are never deleted.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from ..config import settings
from ..database import engine
from ..models import TrackedWallet, WalletCohortMember


LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
SOURCE = "hyperliquid-leaderboard"


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _windows(row: dict) -> dict[str, dict]:
    return {
        str(name): values or {}
        for name, values in (row.get("windowPerformances") or [])
        if name
    }


def _valid_address(value: str) -> bool:
    if not value.startswith("0x") or len(value) != 42:
        return False
    try:
        int(value[2:], 16)
        return True
    except ValueError:
        return False


def _candidate_score(row: dict) -> float:
    windows = _windows(row)
    all_time = windows.get("allTime", {})
    month = windows.get("month", {})
    week = windows.get("week", {})
    pnl = _number(all_time.get("pnl"))
    month_pnl = _number(month.get("pnl"))
    week_pnl = _number(week.get("pnl"))
    roi = _number(all_time.get("roi"))
    month_volume = _number(month.get("vlm"))
    equity = _number(row.get("accountValue"))
    positive_windows = sum(value > 0 for value in (week_pnl, month_pnl, pnl))
    # Excessive capital turnover is difficult to copy after latency and costs.
    # Keep it as a smooth ranking penalty rather than a hard exclusion: directional
    # traders can legitimately turn over quickly during volatile months.
    turnover = month_volume / max(1.0, equity)
    churn_penalty = max(0.0, math.log10(max(1.0, turnover)) - 1.0) * 6
    return (
        math.log10(max(1.0, pnl)) * 7
        + math.log10(max(1.0, month_volume)) * 2
        + math.log10(max(1.0, equity))
        + positive_windows * 8
        + min(1.0, math.log10(max(1.0, 1 + max(0.0, roi))) / 2) * 8
        + max(-1.0, min(1.0, month_pnl / max(100_000.0, equity))) * 5
        - churn_penalty
    )


def select_leaderboard_candidates(rows: list[dict], limit: int) -> list[dict]:
    """Rank financially material, recently profitable leaderboard accounts."""
    eligible: list[tuple[float, dict]] = []
    for row in rows:
        address = str(row.get("ethAddress") or "").strip().lower()
        if not _valid_address(address):
            continue
        windows = _windows(row)
        all_time = windows.get("allTime", {})
        month = windows.get("month", {})
        week = windows.get("week", {})
        if _number(all_time.get("pnl")) < 250_000:
            continue
        if _number(row.get("accountValue")) < 50_000:
            continue
        if _number(month.get("vlm")) < 1_000_000:
            continue
        if _number(month.get("pnl")) <= 0 and _number(week.get("pnl")) <= 0:
            continue
        candidate = {
            "address": address,
            "display_name": str(row.get("displayName") or "").strip(),
            "score": _candidate_score(row),
        }
        eligible.append((candidate["score"], candidate))
    return [candidate for _, candidate in sorted(
        eligible, key=lambda item: item[0], reverse=True,
    )[:max(0, limit)]]


async def discover_candidates(client: httpx.AsyncClient) -> tuple[list[dict], dict]:
    response = await client.get(LEADERBOARD_URL)
    response.raise_for_status()
    payload = response.json()
    leaderboard_rows = payload.get("leaderboardRows") or []
    shortlisted = select_leaderboard_candidates(
        leaderboard_rows, settings.wallet_discovery_candidate_limit,
    )
    selected = shortlisted[:settings.wallet_discovery_limit]
    stats = {
        "leaderboard_rows": len(leaderboard_rows),
        "shortlisted": len(shortlisted),
    }
    return selected, stats


def sync_discovered_wallets(session: Session, selected: list[dict]) -> dict:
    """Atomically activate the new roster and retire wallets outside it."""
    now = datetime.now(timezone.utc)
    existing = {
        wallet.address.lower(): wallet for wallet in session.exec(
            select(TrackedWallet).where(TrackedWallet.venue_slug == "hyperliquid")
        ).all()
    }
    selected_addresses = {candidate["address"] for candidate in selected}
    created = 0
    reactivated = 0
    for rank, candidate in enumerate(selected, 1):
        wallet = existing.get(candidate["address"])
        if wallet is None:
            wallet = TrackedWallet(
                venue_slug="hyperliquid",
                address=candidate["address"],
                label=candidate.get("display_name") or "",
            )
            session.add(wallet)
            existing[candidate["address"]] = wallet
            created += 1
        elif not wallet.is_active:
            wallet.is_active = True
            reactivated += 1
        if candidate.get("display_name") and not wallet.label:
            wallet.label = candidate["display_name"]
        wallet.discovery_source = SOURCE
        wallet.discovery_rank = rank
        wallet.last_discovered_at = now
        session.add(wallet)

    retired_ids: list[int] = []
    for address, wallet in existing.items():
        if address not in selected_addresses and wallet.is_active:
            wallet.is_active = False
            wallet.discovery_rank = None
            session.add(wallet)
            if wallet.id is not None:
                retired_ids.append(wallet.id)

    if retired_ids:
        for member in session.exec(select(WalletCohortMember).where(
            WalletCohortMember.wallet_id.in_(retired_ids),
            WalletCohortMember.enabled == True,  # noqa: E712
        )).all():
            member.enabled = False
            session.add(member)
    session.commit()
    return {
        "active": len(selected),
        "created": created,
        "reactivated": reactivated,
        "retired": len(retired_ids),
    }


async def discover_wallets_once() -> dict:
    async with httpx.AsyncClient(
        timeout=45,
        headers={"User-Agent": "purp-wallet-discovery/1.0"},
    ) as client:
        selected, stats = await discover_candidates(client)
    if len(selected) < settings.wallet_discovery_min_selected:
        raise RuntimeError(
            f"wallet discovery selected only {len(selected)} wallets; "
            "keeping the previous roster"
        )
    with Session(engine) as session:
        changes = sync_discovered_wallets(session, selected)
    return {"ok": True, **stats, **changes}
