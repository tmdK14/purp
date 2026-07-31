"""Idempotent vault-accounting background jobs.

``run_vault_accounting_cycle`` is a callable
cycle of independently idempotent steps, each safe to run twice with the same
``now`` and safe under a second concurrent worker:

1. ``snapshot_interval``   -- one NAV snapshot per vault per interval bucket.
2. ``snapshot_daily``      -- one per vault per UTC day.
3. ``performance_aggregation`` -- recompute and count cached metrics (report
   only; the read path computes on demand and caches at the HTTP layer, so
   this step exists for observability, not authority).
4. ``fee_estimation``      -- count vaults with a positive live accrual.
5. ``fee_settlement``      -- only when ``v1_fee_settlement_enabled``; settles
   the most recently elapsed fee period per vault. The
   ``(vault_id, period_key)`` unique index plus the vault row lock make two
   workers unable to settle the same period twice -- the loser replays.
6. ``invariant_checks``    -- run the ledger checks and raise critical alerts.

Snapshot idempotency comes from the partial unique index on
``(vault_id, trigger, period_key)``: the second run of a bucket collides and
returns the existing row, counting 0.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlmodel import Session, select

from ..config import settings
from ..v1.models import NavSnapshot, Vault
from ..v1.money import q
from ..v1.vaults import invariants
from ..v1.vaults.fees import settle_fees
from ..v1.vaults.marketplace_metrics import refresh_marketplace_metrics
from ..v1.vaults.nav import compute_nav, record_snapshot
from ..v1.vaults.returns import compute_performance


def _active_paper_vaults(session: Session) -> list[Vault]:
    # Live-trading Plan 1: paper vaults are archived read-only — no NAV
    # snapshots, no performance aggregation, no fee settlement may be written
    # for them. The cycle keeps running (invariant checks remain valuable),
    # but it iterates zero vaults until Plan 2 introduces live vaults with
    # their own authoritative accounting inputs.
    del session
    return []


def _periodic_snapshot(
    session: Session, *, now: datetime, trigger: str, period_key: str
) -> int:
    """Write one keyed snapshot per vault, counting only genuinely new rows.

    The pre-check makes the counter deterministic for a same-``now`` re-run;
    a true concurrent race is still safe because ``record_snapshot`` resolves
    the unique-index collision by adopting the winner's row.
    """
    written = 0
    for vault in _active_paper_vaults(session):
        existing = session.exec(
            select(NavSnapshot.id).where(
                NavSnapshot.vault_id == vault.id,
                NavSnapshot.trigger == trigger,
                NavSnapshot.period_key == period_key,
            )
        ).first()
        if existing is not None:
            continue
        record_snapshot(session, vault, now=now, trigger=trigger, period_key=period_key)
        written += 1
    session.flush()
    return written


def snapshot_interval(session: Session, *, now: datetime) -> int:
    """One ``interval`` snapshot per active paper vault per interval bucket."""
    seconds = max(60, settings.v1_nav_snapshot_interval_seconds)
    bucket = int(now.timestamp()) // seconds
    return _periodic_snapshot(
        session, now=now, trigger="interval", period_key=f"interval:{bucket}"
    )


def snapshot_daily(session: Session, *, now: datetime) -> int:
    """One ``day_boundary`` snapshot per active paper vault per UTC day."""
    day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    return _periodic_snapshot(
        session, now=now, trigger="day_boundary", period_key=f"day:{day}"
    )


def performance_aggregation(session: Session, *, now: datetime) -> int:
    """Recompute performance per vault; report how many were computable."""
    computed = 0
    for vault in _active_paper_vaults(session):
        perf = compute_performance(session, vault, now=now)
        if perf.return_all_time is not None:
            computed += 1
    return computed


def fee_estimation(session: Session, *, now: datetime) -> int:
    """Count vaults whose live accrued fee is positive. Writes nothing."""
    positive = 0
    for vault in _active_paper_vaults(session):
        result = compute_nav(session, vault, now=now)
        if result.available and result.accrued_performance_fees > 0:
            positive += 1
    return positive


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def fee_settlement(session: Session, *, now: datetime) -> int:
    """Settle each vault's most recently elapsed fee period, at most once.

    Periods are fixed buckets of ``v1_fee_period_days`` aligned to the vault's
    creation. Only the latest elapsed bucket settles -- earlier missed buckets
    roll into it through the high-water-mark arithmetic, which is exactly what
    "net-new profit above the mark" means.
    """
    if not settings.v1_fee_settlement_enabled:
        return 0
    period = timedelta(days=max(1, settings.v1_fee_period_days))
    settled = 0
    for vault in _active_paper_vaults(session):
        created = _as_utc(vault.created_at)
        elapsed = now - created
        index = int(elapsed / period)
        if index < 1:
            continue
        if vault.performance_fee_bps <= 0 or q(vault.total_shares) == 0:
            continue
        locked = session.exec(
            select(Vault).where(Vault.id == vault.id).with_for_update()
        ).one()
        _accrual, replayed = settle_fees(
            session,
            vault=locked,
            period_start=created + (index - 1) * period,
            period_end=created + index * period,
            period_key=f"fee:{index - 1}",
            now=now,
        )
        if not replayed:
            settled += 1
    session.flush()
    return settled


def invariant_checks(session: Session, *, now: datetime) -> int:
    """Run the ledger checks; every finding becomes a critical alert."""
    findings = invariants.run_invariant_checks(session, now=now)
    if findings:
        invariants.raise_alerts(session, findings)
    return len(findings)


def marketplace_metrics_refresh(session: Session, *, now: datetime) -> int:
    """Upsert the public marketplace-metrics snapshot for every eligible vault.

    Runs after the snapshot steps so the metrics reflect this cycle's NAV
    observations, not the previous one's.
    """
    return refresh_marketplace_metrics(session, now=now)


def run_vault_accounting_cycle(session: Session, *, now: datetime) -> dict[str, int]:
    """One full cycle. Report-only counters, mirroring the paper engine."""
    report = {
        "snapshot_interval": snapshot_interval(session, now=now),
        "snapshot_daily": snapshot_daily(session, now=now),
        "performance_aggregation": performance_aggregation(session, now=now),
        "fee_estimation": fee_estimation(session, now=now),
        "fee_settlement": fee_settlement(session, now=now),
        "invariant_checks": invariant_checks(session, now=now),
        "marketplace_metrics": marketplace_metrics_refresh(session, now=now),
    }
    session.commit()
    return report
