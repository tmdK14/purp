"""Six-hour Hyperliquid and Lighter wallet-roster discovery.

Both venue feeds are candidate sources, never proof of skill. Hyperliquid starts
from its public performance leaderboard. Lighter has no equivalent unauthenticated
wallet leaderboard, so its roster starts from accounts active in recent public
perpetual trades and then applies capital/position gates through the public account
endpoint. The forward-observed scoring pipeline remains the authority on whether
any discovered account can vote.

Venue refreshes are independent and fail closed: a bad response preserves that
venue's last known-good roster. Roster changes only toggle collection, and
historical observations are never deleted.
"""
from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from ..config import settings
from ..database import engine
from ..models import TrackedWallet, WalletCohortMember, WalletScore


HYPERLIQUID_LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
LIGHTER_BASE_URL = "https://mainnet.zklighter.elliot.ai"
HYPERLIQUID_SOURCE = "hyperliquid-leaderboard"
LIGHTER_SOURCE = "lighter-recent-trades"
# Backward-compatible names for callers/tests that predate multi-venue discovery.
LEADERBOARD_URL = HYPERLIQUID_LEADERBOARD_URL
SOURCE = HYPERLIQUID_SOURCE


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


async def discover_hyperliquid_candidates(
    client: httpx.AsyncClient,
) -> tuple[list[dict], dict]:
    response = await client.get(HYPERLIQUID_LEADERBOARD_URL)
    response.raise_for_status()
    payload = response.json()
    leaderboard_rows = payload.get("leaderboardRows") or []
    shortlisted = select_leaderboard_candidates(
        leaderboard_rows, settings.wallet_discovery_candidate_limit,
    )
    lighter_limit = min(
        settings.wallet_discovery_limit,
        max(0, settings.wallet_discovery_lighter_limit),
    )
    hyperliquid_limit = max(0, settings.wallet_discovery_limit - lighter_limit)
    selected = shortlisted[:hyperliquid_limit]
    stats = {
        "leaderboard_rows": len(leaderboard_rows),
        "shortlisted": len(shortlisted),
    }
    return selected, stats


discover_candidates = discover_hyperliquid_candidates


def rank_lighter_trade_accounts(trades: list[dict], limit: int) -> list[dict]:
    """Rank recently active, real Lighter account indices from public trades."""
    activity: dict[int, dict] = defaultdict(
        lambda: {"trade_count": 0, "recent_notional_usd": 0.0, "markets": set()}
    )
    for trade in trades:
        try:
            market_id = int(trade.get("market_id"))
        except (TypeError, ValueError):
            continue
        notional = abs(_number(trade.get("size")) * _number(trade.get("price")))
        if market_id < 0 or notional <= 0:
            continue
        for key in ("ask_account_id", "bid_account_id"):
            try:
                account_index = int(trade.get(key))
            except (TypeError, ValueError):
                continue
            # Lighter uses very large synthetic indices for internal/system
            # counterparties. Track only ordinary user account indices.
            if account_index <= 0 or account_index >= 2**31:
                continue
            row = activity[account_index]
            row["trade_count"] += 1
            row["recent_notional_usd"] += notional
            row["markets"].add(market_id)

    ranked = []
    for account_index, row in activity.items():
        trade_count = row["trade_count"]
        market_count = len(row["markets"])
        notional = row["recent_notional_usd"]
        # Reward material activity and breadth while smoothly penalizing the
        # burstiest accounts, whose decisions are least copyable after latency.
        churn_penalty = max(0, trade_count - 20) * 0.08
        score = (
            math.log10(1.0 + notional) * 8
            + market_count * 3
            + math.log10(1.0 + trade_count) * 2
            - churn_penalty
        )
        ranked.append({
            "address": str(account_index),
            "score": score,
            "trade_count": trade_count,
            "market_count": market_count,
            "recent_notional_usd": notional,
        })
    return sorted(ranked, key=lambda row: row["score"], reverse=True)[:max(0, limit)]


def lighter_account_candidate(activity: dict, account: dict) -> dict | None:
    """Apply capital and actionability gates to one public Lighter account."""
    try:
        account_index = int(account.get("account_index", account.get("index")))
    except (TypeError, ValueError):
        return None
    if str(account_index) != activity.get("address"):
        return None
    positions = [
        position for position in (account.get("positions") or [])
        if abs(_number(position.get("position"))) > 0
    ]
    equity = _number(account.get("total_asset_value"))
    current_notional = sum(abs(_number(position.get("position_value"))) for position in positions)
    if equity < settings.wallet_discovery_lighter_min_equity_usd:
        return None
    if current_notional < settings.wallet_discovery_lighter_min_notional_usd:
        return None
    if len(positions) > settings.wallet_discovery_lighter_max_positions:
        return None
    l1_address = str(account.get("l1_address") or "").strip().lower()
    name = str(account.get("name") or "").strip()
    return {
        **activity,
        "display_name": name or l1_address,
        "l1_address": l1_address,
        "account_value_usd": equity,
        "current_notional_usd": current_notional,
        "position_count": len(positions),
    }


async def _get_json(
    client: httpx.AsyncClient, url: str, *, params: dict | None = None,
) -> dict:
    """Small bounded retry for Lighter's documented rolling-window throttles."""
    for attempt in range(4):
        response = await client.get(url, params=params)
        if response.status_code not in {405, 429}:
            response.raise_for_status()
            return response.json()
        if attempt == 3:
            response.raise_for_status()
        retry_after = _number(response.headers.get("Retry-After"), 0.0)
        await asyncio.sleep(max(retry_after, 0.75 * (2**attempt)))
    raise RuntimeError("unreachable")


async def discover_lighter_candidates(
    client: httpx.AsyncClient,
) -> tuple[list[dict], dict]:
    details_payload = await _get_json(
        client, LIGHTER_BASE_URL + "/api/v1/orderBookDetails", params={"filter": "perp"},
    )
    markets = [
        row for row in (details_payload.get("order_book_details") or [])
        if row.get("market_type") == "perp" and row.get("status") == "active"
    ]
    markets.sort(key=lambda row: _number(row.get("daily_quote_token_volume")), reverse=True)
    markets = markets[:max(1, settings.wallet_discovery_lighter_market_limit)]

    pages = await asyncio.gather(*(
        _get_json(
            client,
            LIGHTER_BASE_URL + "/api/v1/recentTrades",
            params={
                "market_id": int(market["market_id"]),
                "limit": settings.wallet_discovery_lighter_trade_limit,
            },
        )
        for market in markets
    ))
    trades = [trade for page in pages for trade in (page.get("trades") or [])]
    ranked = rank_lighter_trade_accounts(
        trades, settings.wallet_discovery_lighter_candidate_limit,
    )

    selected: list[dict] = []
    screened = 0
    target = min(settings.wallet_discovery_limit, settings.wallet_discovery_lighter_limit)
    # Fetch in rank order and stop as soon as the venue allocation is full. This
    # avoids spending Lighter's per-IP request allowance on unused candidates.
    for activity in ranked:
        payload = await _get_json(
            client,
            LIGHTER_BASE_URL + "/api/v1/account",
            params={"by": "index", "value": activity["address"], "active_only": "true"},
        )
        screened += 1
        accounts = payload.get("accounts") or []
        candidate = lighter_account_candidate(activity, accounts[0]) if accounts else None
        if candidate is not None:
            selected.append(candidate)
        if len(selected) >= target:
            break
    return selected, {
        "markets_sampled": len(markets),
        "trades_sampled": len(trades),
        "active_accounts": len(ranked),
        "accounts_screened": screened,
        "shortlisted": len(selected),
    }


def stabilize_lighter_roster(
    session: Session, discovered: list[dict], limit: int,
) -> list[dict]:
    """Keep enough incumbents to build forward history while rotating new seats."""
    if limit <= 0:
        return []
    incumbents = session.exec(select(TrackedWallet).where(
        TrackedWallet.venue_slug == "lighter",
        TrackedWallet.is_active == True,  # noqa: E712
    )).all()
    discovered_by_address = {str(row["address"]): row for row in discovered}

    def priority(wallet: TrackedWallet) -> tuple:
        score = session.exec(select(WalletScore).where(
            WalletScore.wallet_id == wallet.id
        ).order_by(WalletScore.timestamp.desc())).first()
        current = discovered_by_address.get(wallet.address) or {}
        return (
            bool(score and score.eligible),
            score.completed_episodes if score else 0,
            score.active_days if score else 0,
            score.observations if score else 0,
            _number(current.get("score")),
            -(wallet.discovery_rank or 10_000),
        )

    keep = min(len(incumbents), max(0, int(limit * max(
        0.0, min(1.0, settings.wallet_discovery_lighter_incumbent_share)
    ))))
    retained = sorted(incumbents, key=priority, reverse=True)[:keep]
    selected = [
        discovered_by_address.get(wallet.address) or {
            "address": wallet.address,
            "display_name": wallet.label,
            "score": 0.0,
        }
        for wallet in retained
    ]
    addresses = {row["address"] for row in selected}
    for candidate in discovered:
        if len(selected) >= limit:
            break
        if candidate["address"] not in addresses:
            selected.append(candidate)
            addresses.add(candidate["address"])
    # If this interval produced few new candidates, use the remaining incumbents
    # instead of shrinking a last-known-good roster.
    for wallet in sorted(incumbents, key=priority, reverse=True)[keep:]:
        if len(selected) >= limit:
            break
        if wallet.address not in addresses:
            selected.append({
                "address": wallet.address,
                "display_name": wallet.label,
                "score": 0.0,
            })
            addresses.add(wallet.address)
    return selected


def sync_discovered_wallets(
    session: Session,
    selected: list[dict],
    *,
    venue_slug: str = "hyperliquid",
    source: str = HYPERLIQUID_SOURCE,
) -> dict:
    """Atomically activate the new roster and retire wallets outside it."""
    now = datetime.now(timezone.utc)
    existing = {
        wallet.address.lower(): wallet for wallet in session.exec(
            select(TrackedWallet).where(TrackedWallet.venue_slug == venue_slug)
        ).all()
    }
    selected_addresses = {str(candidate["address"]).strip().lower() for candidate in selected}
    created = 0
    reactivated = 0
    for rank, candidate in enumerate(selected, 1):
        address = str(candidate["address"]).strip().lower()
        wallet = existing.get(address)
        if wallet is None:
            wallet = TrackedWallet(
                venue_slug=venue_slug,
                address=address,
                label=candidate.get("display_name") or "",
            )
            session.add(wallet)
            existing[address] = wallet
            created += 1
        elif not wallet.is_active:
            wallet.is_active = True
            reactivated += 1
        if candidate.get("display_name") and not wallet.label:
            wallet.label = candidate["display_name"]
        wallet.discovery_source = source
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
        hyperliquid_result, lighter_result = await asyncio.gather(
            discover_hyperliquid_candidates(client),
            discover_lighter_candidates(client),
            return_exceptions=True,
        )

    results: dict[str, dict] = {}
    errors: list[str] = []
    with Session(engine) as session:
        lighter_limit = min(
            settings.wallet_discovery_limit,
            max(0, settings.wallet_discovery_lighter_limit),
        )
        hyperliquid_limit = max(0, settings.wallet_discovery_limit - lighter_limit)
        venue_work = (
            (
                "hyperliquid", HYPERLIQUID_SOURCE, hyperliquid_result,
                min(settings.wallet_discovery_min_selected, hyperliquid_limit),
            ),
            (
                "lighter", LIGHTER_SOURCE, lighter_result,
                min(settings.wallet_discovery_lighter_min_selected, lighter_limit),
            ),
        )
        for venue_slug, source, result, minimum in venue_work:
            if isinstance(result, BaseException):
                errors.append(f"{venue_slug}: {type(result).__name__}: {result}")
                continue
            selected, stats = result
            if len(selected) < minimum:
                errors.append(
                    f"{venue_slug}: selected only {len(selected)} accounts; "
                    "kept previous roster"
                )
                continue
            if venue_slug == "lighter":
                selected = stabilize_lighter_roster(
                    session, selected, settings.wallet_discovery_lighter_limit,
                )
            changes = sync_discovered_wallets(
                session, selected, venue_slug=venue_slug, source=source,
            )
            results[venue_slug] = {**stats, **changes}

    if not results:
        raise RuntimeError("; ".join(errors) or "wallet discovery returned no venues")
    return {
        "ok": not errors,
        "active": sum(row["active"] for row in results.values()),
        "created": sum(row["created"] for row in results.values()),
        "reactivated": sum(row["reactivated"] for row in results.values()),
        "retired": sum(row["retired"] for row in results.values()),
        "shortlisted": sum(row.get("shortlisted", 0) for row in results.values()),
        "venues": results,
        "errors": errors,
    }
