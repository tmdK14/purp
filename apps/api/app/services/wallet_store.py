"""Persistence orchestration for wallet observations and cohort scoring.

The paper-vault tick path (``tick_paper_vault``) was removed with the agent
paper-vault runtime: forward paper simulation no longer runs, so no snapshot is
ever marked or written to ``paper_vault_snapshots``.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import func

from sqlmodel import Session, select

from ..config import settings
from ..models import (
    TrackedWallet, WalletCashflow, WalletCohort,
    WalletCohortMember, WalletCoinScore, WalletPositionSnapshot, WalletScore,
    WalletSnapshot, WalletTradeEpisode,
)
from .wallet_episodes import finite_episode_dicts
from .wallet_scoring import (
    cluster_position_vectors, leverage_safety,
    score_copyability, score_wallet,
)


def record_observation(session: Session, data: dict) -> TrackedWallet:
    address = data["address"].strip().lower()
    if not address:
        raise ValueError("address is required")
    wallet = session.exec(select(TrackedWallet).where(
        TrackedWallet.venue_slug == data["venue_slug"], TrackedWallet.address == address
    )).first()
    if wallet is None:
        wallet = TrackedWallet(
            venue_slug=data["venue_slug"], address=address, label=data.get("label", "")
        )
        session.add(wallet)
        session.commit()
        session.refresh(wallet)
    elif data.get("label"):
        wallet.label = data["label"]
        session.add(wallet)

    ts = data.get("observed_at") or datetime.now(timezone.utc)
    net_deposits = data.get("net_deposits_usd")
    if net_deposits is None:
        net_deposits = session.exec(select(func.coalesce(func.sum(WalletCashflow.amount_usd), 0.0)).where(
            WalletCashflow.wallet_id == wallet.id
        )).one()
    adjusted = data["account_value_usd"] - net_deposits if net_deposits is not None else data["account_value_usd"]
    session.add(WalletSnapshot(
        wallet_id=wallet.id, timestamp=ts,
        account_value_usd=data["account_value_usd"], net_deposits_usd=net_deposits,
        adjusted_equity_usd=adjusted, total_notional_usd=data.get("total_notional_usd", 0),
        margin_used_usd=data.get("margin_used_usd"), withdrawable_usd=data.get("withdrawable_usd"),
    ))
    for position in data.get("positions", []):
        session.add(WalletPositionSnapshot(wallet_id=wallet.id, timestamp=ts, **position))
    session.commit()
    return wallet


def record_cashflows(session: Session, wallet: TrackedWallet, cashflows: list[dict]) -> int:
    existing = {
        row.event_id for row in session.exec(select(WalletCashflow).where(
            WalletCashflow.wallet_id == wallet.id
        )).all()
    }
    added = 0
    for flow in cashflows:
        if flow["event_id"] in existing:
            continue
        session.add(WalletCashflow(
            wallet_id=wallet.id, timestamp=flow["timestamp"], event_id=flow["event_id"],
            flow_type=flow["flow_type"], amount_usd=flow["amount_usd"],
            metadata_json=json.dumps(flow.get("metadata") or {}, separators=(",", ":"), default=str),
        ))
        existing.add(flow["event_id"])
        added += 1
    if added:
        session.commit()
    return added


def refresh_wallet_score(session: Session, wallet: TrackedWallet, min_observations: int = 24) -> WalletScore:
    snapshots = session.exec(select(WalletSnapshot).where(
        WalletSnapshot.wallet_id == wallet.id
    ).order_by(WalletSnapshot.timestamp.asc())).all()
    values = [s.adjusted_equity_usd or s.account_value_usd for s in snapshots]
    if snapshots:
        longevity = max(0.0, (snapshots[-1].timestamp - snapshots[0].timestamp).total_seconds() / 86400)
    else:
        longevity = 0.0
    episodes = finite_episode_dicts(session.exec(select(WalletTradeEpisode).where(
        WalletTradeEpisode.wallet_id == wallet.id,
        WalletTradeEpisode.status == "completed",
        WalletTradeEpisode.forward_eligible == True,  # noqa: E712
    )).all())
    result = score_wallet(
        values, longevity_days=longevity, min_observations=min_observations,
        episodes=episodes,
        min_episodes=settings.wallet_min_trade_episodes,
        min_active_days=settings.wallet_min_active_days,
        min_assets=settings.wallet_min_assets,
    )
    score = WalletScore(wallet_id=wallet.id, **result)
    session.add(score)
    for coin in sorted({str(episode.get("coin") or "").upper() for episode in episodes}):
        coin_result = score_copyability(
            episodes, min_episodes=settings.wallet_min_trade_episodes,
            min_active_days=settings.wallet_min_active_days, min_assets=1, coin=coin,
        )
        session.add(WalletCoinScore(
            wallet_id=wallet.id,
            coin=coin,
            completed_episodes=coin_result["completed_episodes"],
            active_days=coin_result["active_days"],
            copy_return_pct=coin_result["copy_return_pct"],
            directional_accuracy=coin_result["directional_accuracy"],
            copy_alpha_lcb_pct=coin_result["copy_alpha_lcb_pct"],
            copyability_score=coin_result["copyability_score"],
            score_confidence=coin_result["score_confidence"],
            eligible=coin_result["eligible"],
            reason=coin_result["reason"],
        ))
    session.commit()
    session.refresh(score)
    return score


def latest_scores(session: Session) -> dict[int, WalletScore]:
    """The most recent score per wallet.

    Fetches one row per wallet via a max-timestamp join rather than loading every
    score ever written and deduping in Python — the scores table grows by one row
    per wallet on every collection pass and is never pruned, so the naive scan
    turned this hot path (leaderboard, vault detail, every tick) into seconds.
    """
    newest = (
        select(WalletScore.wallet_id, func.max(WalletScore.timestamp).label("mt"))
        .group_by(WalletScore.wallet_id)
        .subquery()
    )
    stmt = select(WalletScore).join(
        newest,
        (WalletScore.wallet_id == newest.c.wallet_id) & (WalletScore.timestamp == newest.c.mt),
    )
    out: dict[int, WalletScore] = {}
    for score in session.exec(stmt).all():
        out.setdefault(score.wallet_id, score)  # ties collapse harmlessly
    return out


def latest_coin_scores(session: Session) -> dict[tuple[int, str], WalletCoinScore]:
    newest = (
        select(
            WalletCoinScore.wallet_id,
            WalletCoinScore.coin,
            func.max(WalletCoinScore.timestamp).label("mt"),
        )
        .group_by(WalletCoinScore.wallet_id, WalletCoinScore.coin)
        .subquery()
    )
    stmt = select(WalletCoinScore).join(
        newest,
        (WalletCoinScore.wallet_id == newest.c.wallet_id)
        & (WalletCoinScore.coin == newest.c.coin)
        & (WalletCoinScore.timestamp == newest.c.mt),
    )
    out: dict[tuple[int, str], WalletCoinScore] = {}
    for score in session.exec(stmt).all():
        out.setdefault((score.wallet_id, score.coin), score)
    return out
