"""Persistence orchestration for wallet observations and paper vault ticks."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session, select

from ..models import (
    PaperVault, PaperVaultSnapshot, TrackedWallet, WalletCohort,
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
    scores = session.exec(select(WalletScore).order_by(WalletScore.timestamp.desc())).all()
    out = {}
    for score in scores:
        out.setdefault(score.wallet_id, score)
    return out


def tick_paper_vault(session: Session, vault: PaperVault, price: float, observed_at=None) -> PaperVaultSnapshot:
    cohort = session.get(WalletCohort, vault.cohort_id)
    if cohort is None:
        raise ValueError("vault cohort not found")
    members = session.exec(select(WalletCohortMember).where(
        WalletCohortMember.cohort_id == vault.cohort_id,
        WalletCohortMember.enabled == True,  # noqa: E712
    )).all()
    scores = latest_scores(session)
    positions = []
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
        position = session.exec(select(WalletPositionSnapshot).where(
            WalletPositionSnapshot.wallet_id == member.wallet_id,
            WalletPositionSnapshot.coin == vault.coin,
        ).order_by(WalletPositionSnapshot.timestamp.desc())).first()
        # A missing coin in the latest wallet observation means the wallet is
        # flat. Never carry an older open position forward indefinitely.
        if account and position and position.timestamp == account.timestamp:
            positions.append({
                "skill_score": score.skill_score,
                "account_value_usd": account.account_value_usd,
                "notional_usd": position.notional_usd,
                "signed_size": position.signed_size,
            })

    previous = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == vault.id
    ).order_by(PaperVaultSnapshot.timestamp.desc())).first()
    prior_allocation = previous.target_allocation if previous else 0.0
    signal = consensus_target(
        positions, previous_allocation=prior_allocation,
        entry_threshold=vault.entry_threshold, exit_threshold=vault.exit_threshold,
        min_effective_voices=vault.min_effective_voices,
    )
    marked = {"nav": 100.0, "hold_nav": 100.0, "turnover": abs(signal["target_allocation"])}
    if previous:
        marked = mark_paper_vault(
            previous_nav=previous.nav, previous_hold_nav=previous.hold_nav,
            previous_price=previous.price, current_price=price,
            previous_allocation=previous.target_allocation,
            target_allocation=signal["target_allocation"],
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
