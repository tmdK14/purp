"""Forward-only source-fill ingestion and independent trade episode reconstruction.

Snapshots describe state; fills describe decisions.  This module deliberately
qualifies only complete open-to-flat/reversal episodes first observed after a
wallet entered Purp's registry.  Poll-delayed fills use the market price at
ingestion as Purp's hypothetical fill, so an episode that opened and closed
between two polls cannot inherit the source trader's unavailable entry.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone

from sqlalchemy import delete
from sqlmodel import Session, select

from ..models import TrackedWallet, WalletFillEvent, WalletTradeEpisode


_EPS = 1e-12


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _sign(value: float) -> int:
    return 1 if value > _EPS else -1 if value < -_EPS else 0


def _adverse_price(price: float, side: str, cost_bps: float) -> float:
    half = max(0.0, cost_bps) / 20_000.0
    return price * (1.0 + half if side == "buy" else 1.0 - half)


def record_wallet_fills(
    session: Session,
    wallet: TrackedWallet,
    fills: list[dict],
    *,
    observed_prices: dict[str, float] | None = None,
    ingested_at: datetime | None = None,
    execution_cost_bps: float = 8.0,
    snapshot: bool = False,
) -> int:
    """Persist unseen fills and rebuild the wallet's independent episodes.

    `observed_prices` must be a current market-price map when fills came from a
    delayed REST poll.  A near-real-time stream may omit it and use the event
    price.  Source, ingestion, decision and modeled copy-trade fill times remain
    separate columns even where the modeled copy decision is immediate.
    """
    if not fills:
        return 0
    now = _utc(ingested_at or datetime.now(timezone.utc))
    prices = {str(k).upper(): float(v) for k, v in (observed_prices or {}).items() if v}
    existing = {
        row for row in session.exec(
            select(WalletFillEvent.venue_fill_id).where(WalletFillEvent.wallet_id == wallet.id)
        ).all()
    }
    added = 0
    for index, raw in enumerate(fills):
        ts = raw.get("source_event_at") or raw.get("timestamp")
        if not isinstance(ts, datetime):
            continue
        ts = _utc(ts)
        coin = str(raw.get("coin") or "").upper()
        price = float(raw.get("price") or 0.0)
        size = abs(float(raw.get("size") or 0.0))
        side = str(raw.get("side") or "").lower()
        start = float(raw.get("start_position") or 0.0)
        if not coin or price <= 0 or size <= 0 or side not in {"buy", "sell"}:
            continue
        venue_fill_id = str(
            raw.get("venue_fill_id")
            or raw.get("tid")
            or raw.get("hash")
            or f"{int(ts.timestamp() * 1000)}:{coin}:{side}:{price}:{size}:{index}"
        )
        if venue_fill_id in existing:
            continue
        delta = size if side == "buy" else -size
        end = float(raw.get("end_position") if raw.get("end_position") is not None else start + delta)
        session.add(WalletFillEvent(
            wallet_id=wallet.id,
            venue_fill_id=venue_fill_id,
            coin=coin,
            side=side,
            direction=str(raw.get("direction") or ""),
            price=price,
            size=size,
            start_position=start,
            end_position=end,
            closed_pnl_usd=float(raw.get("closed_pnl_usd") or 0.0),
            fee_usd=float(raw.get("fee_usd") or 0.0),
            crossed=bool(raw.get("crossed")),
            source_event_at=ts,
            ingested_at=now,
            observed_market_price=prices.get(coin),
            forward_eligible=not snapshot,
            raw_json=json.dumps(raw.get("raw") or raw, separators=(",", ":"), default=str),
        ))
        existing.add(venue_fill_id)
        added += 1
    if not added:
        return 0
    session.commit()
    rebuild_trade_episodes(session, wallet, execution_cost_bps=execution_cost_bps)
    return added


def rebuild_trade_episodes(
    session: Session,
    wallet: TrackedWallet,
    *,
    execution_cost_bps: float = 8.0,
) -> int:
    """Deterministically reconstruct open-to-close/reversal decisions from fills."""
    fills = session.exec(
        select(WalletFillEvent)
        .where(WalletFillEvent.wallet_id == wallet.id)
        .order_by(WalletFillEvent.source_event_at.asc(), WalletFillEvent.id.asc())
    ).all()
    session.execute(delete(WalletTradeEpisode).where(WalletTradeEpisode.wallet_id == wallet.id))

    open_by_coin: dict[str, dict] = {}
    episodes: list[WalletTradeEpisode] = []
    first_observed = _utc(wallet.first_observed_at)

    def open_episode(fill: WalletFillEvent, position: float) -> None:
        if _sign(position) == 0:
            return
        source = fill.price
        observed = fill.observed_market_price or source
        copy = _adverse_price(
            observed, "buy" if position > 0 else "sell", execution_cost_bps
        )
        open_by_coin[fill.coin] = {
            "side": "long" if position > 0 else "short",
            "source_open_at": fill.source_event_at,
            "open_ingested_at": fill.ingested_at,
            "decision_at": fill.ingested_at,
            "simulated_entry_at": fill.ingested_at,
            "source_entry_price": source,
            "simulated_entry_price": copy,
            "source_open_fill_id": fill.venue_fill_id,
            "position": position,
            "entry_size": abs(position),
            "forward_eligible": fill.forward_eligible and _utc(fill.source_event_at) >= first_observed,
        }

    def close_episode(fill: WalletFillEvent) -> None:
        state = open_by_coin.pop(fill.coin, None)
        if state is None:
            return
        direction = 1.0 if state["side"] == "long" else -1.0
        source_exit = fill.price
        observed_exit = fill.observed_market_price or source_exit
        copy_exit = _adverse_price(
            observed_exit, "sell" if direction > 0 else "buy", execution_cost_bps
        )
        source_return = direction * (source_exit / state["source_entry_price"] - 1.0) * 100
        copy_return = direction * (copy_exit / state["simulated_entry_price"] - 1.0) * 100
        episodes.append(WalletTradeEpisode(
            wallet_id=wallet.id,
            coin=fill.coin,
            side=state["side"],
            status="completed",
            source_open_at=state["source_open_at"],
            open_ingested_at=state["open_ingested_at"],
            decision_at=state["decision_at"],
            simulated_entry_at=state["simulated_entry_at"],
            source_entry_price=state["source_entry_price"],
            simulated_entry_price=state["simulated_entry_price"],
            source_close_at=fill.source_event_at,
            close_ingested_at=fill.ingested_at,
            simulated_exit_at=fill.ingested_at,
            source_exit_price=source_exit,
            simulated_exit_price=copy_exit,
            source_return_pct=round(source_return, 8),
            copy_return_pct=round(copy_return, 8),
            # Cash is the appropriate benchmark for a signed, unlevered
            # directional paper copy. A broader market beta benchmark can be
            # supplied in a later model version without rewriting source events.
            copy_alpha_pct=round(copy_return, 8),
            execution_cost_bps=execution_cost_bps,
            source_open_fill_id=state["source_open_fill_id"],
            source_close_fill_id=fill.venue_fill_id,
            forward_eligible=state["forward_eligible"],
        ))

    for fill in fills:
        start_sign = _sign(fill.start_position)
        end_sign = _sign(fill.end_position)
        current = open_by_coin.get(fill.coin)

        # If the position began before Purp observed it, do not manufacture an
        # entry. A later reversal is a fresh, observable decision and can start.
        if current is None:
            if start_sign == 0 and end_sign != 0:
                open_episode(fill, fill.end_position)
            elif start_sign != 0 and end_sign != 0 and start_sign != end_sign:
                open_episode(fill, fill.end_position)
            continue

        if end_sign == 0:
            close_episode(fill)
            continue
        if start_sign != 0 and end_sign != start_sign:
            close_episode(fill)
            open_episode(fill, fill.end_position)
            continue

        # A material add is part of the same independent episode, but Purp would
        # resize at the newly observed price. Re-average both source and copy
        # entries; reductions do not move entry.
        prior_abs = abs(fill.start_position)
        end_abs = abs(fill.end_position)
        if end_abs > prior_abs + _EPS:
            added = end_abs - prior_abs
            source = fill.price
            observed = fill.observed_market_price or source
            copy = _adverse_price(observed, fill.side, execution_cost_bps)
            denom = current["entry_size"] + added
            current["source_entry_price"] = (
                current["source_entry_price"] * current["entry_size"] + source * added
            ) / denom
            current["simulated_entry_price"] = (
                current["simulated_entry_price"] * current["entry_size"] + copy * added
            ) / denom
            current["entry_size"] = denom
        current["position"] = fill.end_position

    for coin, state in open_by_coin.items():
        episodes.append(WalletTradeEpisode(
            wallet_id=wallet.id,
            coin=coin,
            side=state["side"],
            status="open",
            source_open_at=state["source_open_at"],
            open_ingested_at=state["open_ingested_at"],
            decision_at=state["decision_at"],
            simulated_entry_at=state["simulated_entry_at"],
            source_entry_price=state["source_entry_price"],
            simulated_entry_price=state["simulated_entry_price"],
            execution_cost_bps=execution_cost_bps,
            source_open_fill_id=state["source_open_fill_id"],
            forward_eligible=state["forward_eligible"],
        ))

    session.add_all(episodes)
    session.commit()
    return len(episodes)


def episode_delay_seconds(episode: WalletTradeEpisode) -> float:
    return max(
        0.0,
        (_utc(episode.simulated_entry_at) - _utc(episode.source_open_at)).total_seconds(),
    )


def finite_episode_dicts(episodes: list[WalletTradeEpisode]) -> list[dict]:
    """Small serialization helper used by scoring and tests."""
    out = []
    for episode in episodes:
        if (
            episode.status != "completed"
            or not episode.forward_eligible
            or episode.copy_alpha_pct is None
            or not math.isfinite(episode.copy_alpha_pct)
        ):
            continue
        out.append({
            "coin": episode.coin,
            "opened_at": episode.source_open_at,
            "closed_at": episode.source_close_at,
            "copy_return_pct": episode.copy_return_pct,
            "copy_alpha_pct": episode.copy_alpha_pct,
            "delay_seconds": episode_delay_seconds(episode),
        })
    return out
