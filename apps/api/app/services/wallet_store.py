"""Persistence orchestration for wallet observations and paper vault ticks."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import func

from sqlmodel import Session, select

from ..config import settings
from ..models import (
    PaperVault, PaperVaultSnapshot, TrackedWallet, WalletCashflow, WalletCohort,
    WalletCohortMember, WalletPositionSnapshot, WalletScore, WalletSnapshot,
)
from .wallet_scoring import consensus_target, mark_paper_vault, score_wallet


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
    result = score_wallet(values, longevity_days=longevity, min_observations=min_observations)
    score = WalletScore(wallet_id=wallet.id, **result)
    session.add(score)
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


def purge_presignal_vault_history(session: Session) -> dict:
    """Drop vault snapshots recorded before any wallet had ever been observed.

    A vault with no cohort behind it marks flat on every tick, and the
    marketplace reports that as beating hold with zero drawdown — performance no
    strategy produced. Those rows record an outage, not a decision, and left in
    place they inflate vs_hold and suppress max_drawdown for the life of the
    vault. The cutoff is the first wallet observation rather than a vault list,
    because that is the moment a consensus could first exist at all.

    Refuses to run before that observation exists: every snapshot would qualify,
    and the same gap would immediately re-accrue.
    """
    first_observation = session.exec(select(func.min(WalletSnapshot.timestamp))).one()
    if first_observation is None:
        return {
            "ok": False,
            "reason": "no wallet observations yet; seed wallets before purging",
            "deleted": 0,
        }
    stale = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.timestamp < first_observation
    )).all()
    affected = sorted({row.vault_id for row in stale})
    for row in stale:
        session.delete(row)
    session.commit()
    remaining = session.exec(select(func.count(PaperVaultSnapshot.id))).one()
    return {
        "ok": True,
        "first_observation": first_observation,
        "deleted": len(stale),
        "vaults_affected": affected,
        "snapshots_remaining": remaining,
    }


def eligible_cohort_positions(
    session: Session, cohort: WalletCohort, *, max_votes: int | None = None,
) -> dict[str, list[dict]]:
    """Latest positions per coin from cohort members that clear the skill gates.

    Each wallet votes with at most `max_votes` positions, highest conviction
    first, because breadth is not conviction. Left uncapped, a wallet running a
    market-neutral basis book short across 169 coins at ~1% of equity per leg
    casts 169 near-full votes — the weighting only spans 1.0x to 1.75x on
    conviction — and drowns out a focused trader holding two 50%-of-equity views.

    Built once per collection pass and shared by every vault: resolving this
    per vault re-read each member's account and position rows N times over.
    """
    if max_votes is None:
        max_votes = settings.wallet_max_votes
    members = session.exec(select(WalletCohortMember).where(
        WalletCohortMember.cohort_id == cohort.id,
        WalletCohortMember.enabled == True,  # noqa: E712
    )).all()
    scores = latest_scores(session)
    by_coin: dict[str, list[dict]] = {}
    for member in members:
        score = scores.get(member.wallet_id)
        if (
            score is None or not score.eligible
            or score.observations < cohort.min_observations
            or score.skill_score < cohort.min_skill_score
        ):
            continue
        account = session.exec(select(WalletSnapshot).where(
            WalletSnapshot.wallet_id == member.wallet_id
        ).order_by(WalletSnapshot.timestamp.desc())).first()
        if account is None:
            continue
        # Reading only the newest observation's positions is what makes a coin
        # absent from it mean "flat" — an older open position must never be
        # carried forward indefinitely.
        positions = session.exec(select(WalletPositionSnapshot).where(
            WalletPositionSnapshot.wallet_id == member.wallet_id,
            WalletPositionSnapshot.timestamp == account.timestamp,
        )).all()
        # Equity is fixed per wallet, so ranking on notional ranks on conviction.
        positions = sorted(positions, key=lambda item: -abs(item.notional_usd))[:max_votes]
        for position in positions:
            by_coin.setdefault(position.coin, []).append({
                "skill_score": score.skill_score,
                "account_value_usd": account.account_value_usd,
                "notional_usd": position.notional_usd,
                "signed_size": position.signed_size,
            })
    return by_coin


def tick_paper_vault(
    session: Session, vault: PaperVault, price: float, observed_at=None,
    *, annualized_funding: float | None = None, execution_cost_bps: float = 0.0,
    positions: list[dict] | None = None,
) -> PaperVaultSnapshot:
    cohort = session.get(WalletCohort, vault.cohort_id)
    if cohort is None:
        raise ValueError("vault cohort not found")
    if positions is None:
        positions = eligible_cohort_positions(session, cohort).get(vault.coin, [])

    previous = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == vault.id
    ).order_by(PaperVaultSnapshot.timestamp.desc())).first()
    prior_allocation = previous.target_allocation if previous else 0.0
    signal = consensus_target(
        positions, previous_allocation=prior_allocation,
        entry_threshold=vault.entry_threshold, exit_threshold=vault.exit_threshold,
        min_effective_voices=vault.min_effective_voices,
    )
    marked = {
        "nav": 100.0, "gross_nav": 100.0, "hold_nav": 100.0,
        "turnover": abs(signal["target_allocation"]), "funding_cost_usd": 0.0,
        "execution_cost_usd": 0.0, "cost_model": "frictionless",
    }
    if not previous and execution_cost_bps > 0:
        initial_cost = 100.0 * marked["turnover"] * execution_cost_bps / 10_000
        marked.update(
            nav=round(100.0 - initial_cost, 8),
            execution_cost_usd=round(initial_cost, 8),
            cost_model="funding_plus_spread_impact",
        )
    if previous:
        now = observed_at or datetime.now(timezone.utc)
        previous_ts = previous.timestamp
        if previous_ts.tzinfo is None:
            previous_ts = previous_ts.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        elapsed_hours = max(0.0, (now - previous_ts).total_seconds() / 3600)
        marked = mark_paper_vault(
            previous_nav=previous.nav, previous_hold_nav=previous.hold_nav,
            previous_price=previous.price, current_price=price,
            previous_allocation=previous.target_allocation,
            target_allocation=signal["target_allocation"],
            annualized_funding=annualized_funding,
            elapsed_hours=elapsed_hours,
            execution_cost_bps=execution_cost_bps,
        )
    snapshot = PaperVaultSnapshot(
        vault_id=vault.id, timestamp=observed_at or datetime.now(timezone.utc), price=price,
        raw_verdict=signal["raw_verdict"], target_allocation=signal["target_allocation"],
        effective_voices=signal["effective_voices"],
        contributing_wallets=signal["contributing_wallets"], **marked,
    )
    session.add(snapshot)
    session.commit()
    session.refresh(snapshot)
    return snapshot
