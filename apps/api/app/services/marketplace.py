"""Comparable strategy performance and fee disclosure helpers."""
from __future__ import annotations

from sqlmodel import Session, select

from ..models import PaperVault, PaperVaultSnapshot, StrategyFeeAccrual, StrategyListing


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


def strategy_metrics(session: Session, listing: StrategyListing) -> dict:
    vault = session.get(PaperVault, listing.paper_vault_id)
    snapshots = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == listing.paper_vault_id
    ).order_by(PaperVaultSnapshot.timestamp.asc())).all()
    fees = session.exec(select(StrategyFeeAccrual).where(
        StrategyFeeAccrual.strategy_id == listing.id
    )).all()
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
        "hold_return_pct": round(hold_return, 4),
        "vs_hold_pct": round(strategy_return - hold_return, 4),
        "max_drawdown_pct": round(_max_drawdown([s.nav for s in snapshots]) * 100, 4),
        "turnover": round(sum(s.turnover for s in snapshots), 6),
        "current_allocation": latest.target_allocation if latest else 0.0,
        "effective_voices": latest.effective_voices if latest else 0.0,
        "contributing_wallets": latest.contributing_wallets if latest else 0,
        "fees": {
            "management_fee_bps_annual": listing.management_fee_bps_annual,
            "performance_fee_bps": listing.performance_fee_bps,
            "execution_fee_bps": listing.execution_fee_bps,
            "accrued_usd": round(sum(f.amount_usd for f in fees), 8),
            "accrued_by_type": by_type,
        },
        "minimum_allocation_usd": listing.minimum_allocation_usd,
        "capacity_usd": listing.capacity_usd,
        "featured": listing.featured,
        "disclaimer": "Forward-recorded paper results before unrecorded funding and slippage." if listing.status == "paper" else "Live strategy results; review fees, drawdown, and venue risk.",
    }


def fee_amount(basis_usd: float, rate_bps: float) -> float:
    if basis_usd < 0 or rate_bps < 0:
        raise ValueError("fee basis and rate must be non-negative")
    return round(basis_usd * rate_bps / 10_000.0, 8)
