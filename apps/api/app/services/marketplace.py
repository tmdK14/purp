"""Comparable strategy performance and fee disclosure helpers."""
from __future__ import annotations

import time

from sqlalchemy import func
from sqlmodel import Session, select

from ..models import (
    PaperVault, PaperVaultSnapshot, StrategyFeeAccrual, StrategyListing,
    TrackedWallet, WalletCohortMember, WalletPositionSnapshot,
    WalletSnapshot,
)
from .wallet_store import eligible_cohort_positions, latest_scores


# The marketplace list is a read model: it changes only when the wallet job
# records a new vault tick, but reconstructing it from the full snapshot history
# can take tens of seconds on the production database. Build it off the request
# path and swap the complete list atomically so readers never wait on that work.
_strategy_list_cache: dict = {"rows": None, "built_at": 0.0}


def _max_drawdown(values: list[float]) -> float:
    if not values:
        return 0.0
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst


def _strategy_metrics_payload(
    listing: StrategyListing,
    vault: PaperVault | None,
    snapshots: list[PaperVaultSnapshot],
    fees: list[StrategyFeeAccrual],
) -> dict:
    """Build the public row from already-loaded data.

    Keeping serialization separate from loading lets the marketplace list fetch
    all vaults, snapshots, and fees in three queries instead of repeating those
    queries for every listed strategy.
    """
    first = snapshots[0] if snapshots else None
    latest = snapshots[-1] if snapshots else None
    track_days = ((latest.timestamp - first.timestamp).total_seconds() / 86400) if first and latest else 0.0
    start_nav = first.nav if first else 100.0
    start_hold = first.hold_nav if first else 100.0
    strategy_return = ((latest.nav / start_nav) - 1) * 100 if latest and start_nav else 0.0
    hold_return = ((latest.hold_nav / start_hold) - 1) * 100 if latest and start_hold else 0.0
    by_type = {}
    for fee in fees:
        by_type[fee.fee_type] = round(by_type.get(fee.fee_type, 0.0) + fee.amount_usd, 8)
    funding_cost = sum(snapshot.funding_cost_usd for snapshot in snapshots)
    execution_cost = sum(snapshot.execution_cost_usd for snapshot in snapshots)
    modeled_cost = funding_cost + execution_cost
    return {
        "strategy_id": listing.id,
        "slug": listing.slug,
        "name": listing.name,
        "description": listing.description,
        "status": listing.status,
        "paper": listing.status == "paper",
        "risk_tier": listing.risk_tier,
        "coin": vault.coin if vault else "",
        "track_days": round(track_days, 2),
        "observations": len(snapshots),
        "nav": latest.nav if latest else None,
        "return_pct": round(strategy_return, 4),
        "gross_return_pct": round(strategy_return + (modeled_cost / start_nav * 100 if start_nav else 0), 4),
        "hold_return_pct": round(hold_return, 4),
        "vs_hold_pct": round(strategy_return - hold_return, 4),
        "max_drawdown_pct": round(_max_drawdown([s.nav for s in snapshots]) * 100, 4),
        "turnover": round(sum(s.turnover for s in snapshots), 6),
        "current_allocation": latest.target_allocation if latest else 0.0,
        "effective_voices": latest.effective_voices if latest else 0.0,
        "min_effective_voices": vault.min_effective_voices if vault else 3.0,
        "contributing_wallets": latest.contributing_wallets if latest else 0,
        "independent_clusters": latest.independent_clusters if latest else 0.0,
        "confidence_low": latest.confidence_low if latest else 0.0,
        "confidence_high": latest.confidence_high if latest else 0.0,
        "data_coverage": latest.data_coverage if latest else 0.0,
        "visibility_confidence": latest.visibility_confidence if latest else 0.0,
        "signal_age_seconds": latest.signal_age_seconds if latest else None,
        "expected_cost_bps": latest.expected_cost_bps if latest else 0.0,
        "signal_reason": latest.signal_reason if latest else "no_signal",
        "model_version": latest.model_version if latest else "vault-signal-v2.0",
        "fees": {
            "management_fee_bps_annual": listing.management_fee_bps_annual,
            "performance_fee_bps": listing.performance_fee_bps,
            "execution_fee_bps": listing.execution_fee_bps,
            "accrued_usd": round(sum(f.amount_usd for f in fees), 8),
            "accrued_by_type": by_type,
        },
        "modeled_costs": {
            "funding_usd": round(funding_cost, 8),
            "execution_usd": round(execution_cost, 8),
            "total_usd": round(modeled_cost, 8),
        },
        "minimum_allocation_usd": listing.minimum_allocation_usd,
        "capacity_usd": listing.capacity_usd,
        "featured": listing.featured,
        "disclaimer": "Forward-recorded paper results after modeled funding and spread/impact costs; no capital is deployed." if listing.status == "paper" else "Live strategy results; review fees, drawdown, and venue risk.",
    }


def strategy_metrics(session: Session, listing: StrategyListing) -> dict:
    vault = session.get(PaperVault, listing.paper_vault_id)
    snapshots = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == listing.paper_vault_id
    ).order_by(PaperVaultSnapshot.timestamp.asc())).all()
    fees = session.exec(select(StrategyFeeAccrual).where(
        StrategyFeeAccrual.strategy_id == listing.id
    )).all()
    return _strategy_metrics_payload(listing, vault, list(snapshots), list(fees))


def strategy_metrics_batch(
    session: Session, listings: list[StrategyListing],
) -> list[dict]:
    """Load marketplace metrics for every listing with a fixed query count."""
    if not listings:
        return []

    vault_ids = list({listing.paper_vault_id for listing in listings})
    vaults = {
        vault.id: vault for vault in session.exec(
            select(PaperVault).where(PaperVault.id.in_(vault_ids))
        ).all()
    }

    snapshots_by_vault: dict[int, list[PaperVaultSnapshot]] = {
        vault_id: [] for vault_id in vault_ids
    }
    snapshots = session.exec(
        select(PaperVaultSnapshot)
        .where(PaperVaultSnapshot.vault_id.in_(vault_ids))
        .order_by(PaperVaultSnapshot.vault_id, PaperVaultSnapshot.timestamp.asc())
    ).all()
    for snapshot in snapshots:
        snapshots_by_vault.setdefault(snapshot.vault_id, []).append(snapshot)

    listing_ids = [listing.id for listing in listings if listing.id is not None]
    fees_by_strategy: dict[int, list[StrategyFeeAccrual]] = {
        strategy_id: [] for strategy_id in listing_ids
    }
    if listing_ids:
        for fee in session.exec(
            select(StrategyFeeAccrual).where(
                StrategyFeeAccrual.strategy_id.in_(listing_ids)
            )
        ).all():
            fees_by_strategy.setdefault(fee.strategy_id, []).append(fee)

    return [
        _strategy_metrics_payload(
            listing,
            vaults.get(listing.paper_vault_id),
            snapshots_by_vault.get(listing.paper_vault_id, []),
            fees_by_strategy.get(listing.id, []) if listing.id is not None else [],
        )
        for listing in listings
    ]


def refresh_strategy_metrics_cache(session: Session) -> list[dict]:
    """Rebuild the marketplace read model from committed DB state.

    Paper strategies are archived: their only performance source is paper vault
    snapshots, which are frozen simulated results. They are excluded from the
    consumer read model entirely, so ranked marketplace output never serves
    simulated performance. Only genuinely live (non-paper) listings are served.
    """
    listings = [
        listing
        for listing in session.exec(select(StrategyListing)).all()
        if listing.status != "paper"
    ]
    rows = strategy_metrics_batch(session, listings)
    _strategy_list_cache["rows"] = rows
    _strategy_list_cache["built_at"] = time.time()
    return list(rows)


def cached_strategy_metrics() -> list[dict] | None:
    """Return a sortable list copy without touching the database."""
    rows = _strategy_list_cache["rows"]
    return list(rows) if rows is not None else None


def strategy_metrics_cache_age_seconds() -> float | None:
    if _strategy_list_cache["rows"] is None:
        return None
    return time.time() - _strategy_list_cache["built_at"]


def fee_amount(basis_usd: float, rate_bps: float) -> float:
    if basis_usd < 0 or rate_bps < 0:
        raise ValueError("fee basis and rate must be non-negative")
    return round(basis_usd * rate_bps / 10_000.0, 8)


def strategy_drivers(session: Session, listing: StrategyListing) -> list[dict]:
    vault = session.get(PaperVault, listing.paper_vault_id)
    if vault is None:
        return []
    from ..models import WalletCohort

    cohort = session.get(WalletCohort, vault.cohort_id)
    eligible_rows = eligible_cohort_positions(session, cohort).get(vault.coin, []) if cohort else []
    vote_by_wallet = {row["wallet_id"]: row for row in eligible_rows}
    scores = latest_scores(session)
    members = session.exec(select(WalletCohortMember).where(
        WalletCohortMember.cohort_id == vault.cohort_id,
        WalletCohortMember.enabled == True,  # noqa: E712
    )).all()
    wallet_ids = [m.wallet_id for m in members]
    if not wallet_ids:
        return []

    # Resolve wallets, latest account snapshot, and latest position on this coin in
    # a few set-based queries instead of three per member — the per-member version
    # ran ~N round-trips and was the bulk of the vault-detail latency.
    wallets = {
        w.id: w for w in session.exec(
            select(TrackedWallet).where(TrackedWallet.id.in_(wallet_ids))
        ).all()
    }
    accounts = _latest_per_wallet(session, WalletSnapshot, wallet_ids)
    positions = _latest_per_wallet(
        session, WalletPositionSnapshot, wallet_ids, coin=vault.coin
    )

    drivers = []
    for member in members:
        wallet = wallets.get(member.wallet_id)
        score = scores.get(member.wallet_id)
        account = accounts.get(member.wallet_id)
        position = positions.get(member.wallet_id)
        # A position from an older observation than the latest account snapshot
        # means the wallet is no longer holding this coin — skip it.
        if not wallet or not score or not account or not position or position.timestamp != account.timestamp:
            continue
        vote = vote_by_wallet.get(member.wallet_id)
        if vote is None:
            continue
        drivers.append({
            "wallet_id": wallet.id,
            "address": wallet.address,
            "label": wallet.label,
            "side": "long" if position.signed_size > 0 else "short",
            "notional_usd": position.notional_usd,
            "account_value_usd": account.account_value_usd,
            "conviction": round(position.notional_usd / account.account_value_usd, 6) if account.account_value_usd else 0,
            "skill_score": score.skill_score,
            "copyability_score": vote["copyability_score"],
            "score_confidence": vote["score_confidence"],
            "visibility_confidence": vote["visibility_confidence"],
            "leverage_safety": vote["leverage_safety"],
            "cluster_id": vote["cluster_id"],
        })
    drivers.sort(key=lambda row: (-row["copyability_score"], -row["notional_usd"]))
    return drivers


def _latest_per_wallet(session: Session, model, wallet_ids: list[int], *, coin: str | None = None) -> dict:
    """Newest row of `model` per wallet (optionally filtered to one coin), in one query."""
    conditions = [model.wallet_id.in_(wallet_ids)]
    if coin is not None:
        conditions.append(model.coin == coin)
    newest = (
        select(model.wallet_id, func.max(model.timestamp).label("mt"))
        .where(*conditions)
        .group_by(model.wallet_id)
        .subquery()
    )
    stmt = select(model).join(
        newest, (model.wallet_id == newest.c.wallet_id) & (model.timestamp == newest.c.mt)
    )
    out: dict = {}
    for row in session.exec(stmt).all():
        out.setdefault(row.wallet_id, row)
    return out
