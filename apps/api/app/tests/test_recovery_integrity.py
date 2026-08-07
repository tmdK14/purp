"""Recovery integrity suite: a clean world, then one crafted violation each.

Each new check is proven both ways -- it fires on a crafted violation and is
absent on clean data (non-vacuous) -- and ``run_integrity`` is proven to write
nothing (no INSERT/UPDATE/DELETE reaches the engine, and the session leaves no
pending changes).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.models import AuditEvent
from app.tests.conftest import count_queries
from app.v1.models import (
    FeatureFlagOverride,
    FeeAccrual,
    IdempotencyRecord,
    NavSnapshot,
    Vault,
    VaultTransaction,
)
from app.v1.money import q
from app.v1.recovery.integrity import run_integrity


NOW = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)


def _clean_settings() -> SimpleNamespace:
    """All three live-execution gates off (the recovery-safe default)."""
    return SimpleNamespace(
        restricted_live_enabled=False,
        public_live_enabled=False,
        agent_live_trading_enabled=False,
    )


@pytest.fixture()
def engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


_AGENT_SEQ = [0]


def _add_vault(session: Session, *, name: str, cash: str = "0", total_shares: str = "0") -> Vault:
    # vaults.agent_id is unique; hand each vault a fresh agent id.
    _AGENT_SEQ[0] += 1
    vault = Vault(
        agent_id=_AGENT_SEQ[0],
        name=name,
        mode="restricted_live",
        status="active",
        cash_balance=q(Decimal(cash)),
        total_shares=q(Decimal(total_shares)),
    )
    session.add(vault)
    session.flush()
    return vault


def _completed_deposit(session: Session, vault: Vault, *, amount: str, key: str) -> None:
    session.add(
        VaultTransaction(
            vault_id=vault.id,
            user_id=1,
            transaction_type="deposit",
            asset_amount=q(Decimal(amount)),
            status="completed",
            idempotency_key=key,
            metadata_={"paper": True},
        )
    )


def _report(engine, *, settings=None, now=NOW):
    with Session(engine) as session:
        return run_integrity(session, settings=settings or _clean_settings(), now=now)


# ---------------------------------------------------------------------------
# Clean world
# ---------------------------------------------------------------------------


def test_clean_dataset_is_ok(engine):
    with Session(engine) as session:
        # A vault whose cash matches its ledger and a vault with no ledger at all.
        v1 = _add_vault(session, name="Balanced", cash="1000")
        _completed_deposit(session, v1, amount="1000", key="seed-1")
        _add_vault(session, name="Empty")
        session.commit()

    report = _report(engine)
    assert report.ok is True
    assert report.counts_by_severity["critical"] == 0
    assert report.counts_by_severity["high"] == 0
    assert report.findings == []
    # Every logical check name is advertised as run.
    assert "LIVE_EXECUTION_ENABLED" in report.checks_run
    assert "LEDGER_UNBALANCED" in report.checks_run


def _codes(report) -> set[str]:
    return {f.code for f in report.findings}


# ---------------------------------------------------------------------------
# LEDGER_UNBALANCED
# ---------------------------------------------------------------------------


def test_ledger_unbalanced_fires_on_cash_drift(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="Drifted", cash="0")
        _completed_deposit(session, vault, amount="1000", key="seed-1")
        session.commit()

    report = _report(engine)
    assert "LEDGER_UNBALANCED" in _codes(report)
    assert report.ok is False


def test_ledger_unbalanced_absent_when_cash_matches(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="Matched", cash="1000")
        _completed_deposit(session, vault, amount="1000", key="seed-1")
        session.commit()

    assert "LEDGER_UNBALANCED" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# NAV_RECOMPUTE_DIVERGES
# ---------------------------------------------------------------------------


def _add_nav(session: Session, vault: Vault, *, net_assets: str) -> None:
    # cash(100) + position(0) + receivables(0) - liabilities(0)
    #   - (trading_fees(0) + performance_fees(0)) = 100
    session.add(
        NavSnapshot(
            vault_id=vault.id,
            status="complete",
            cash_balance=q(Decimal("100")),
            position_value=q(Decimal("0")),
            receivables=q(Decimal("0")),
            liabilities=q(Decimal("0")),
            accrued_trading_fees=q(Decimal("0")),
            accrued_performance_fees=q(Decimal("0")),
            net_assets=q(Decimal(net_assets)),
        )
    )


def test_nav_recompute_fires_when_components_do_not_re_add(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="BadNav")
        _add_nav(session, vault, net_assets="999")  # components re-add to 100
        session.commit()

    report = _report(engine)
    assert "NAV_RECOMPUTE_DIVERGES" in _codes(report)
    assert report.ok is False


def test_nav_recompute_absent_when_components_re_add(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="GoodNav")
        _add_nav(session, vault, net_assets="100")
        session.commit()

    assert "NAV_RECOMPUTE_DIVERGES" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# IDEMPOTENCY_PARTIAL
# ---------------------------------------------------------------------------


def _add_idempotency(
    session: Session,
    *,
    status: str,
    resource_type: str,
    created_at: datetime,
    completed_at: datetime | None,
    key: str,
) -> None:
    session.add(
        IdempotencyRecord(
            principal_type="user",
            principal_id="1",
            endpoint="/v1/vaults/1/deposits",
            idempotency_key=key,
            request_hash="hash",
            status=status,
            resource_type=resource_type,
            created_at=created_at,
            completed_at=completed_at,
            expires_at=created_at + timedelta(days=1),
        )
    )


def test_idempotency_partial_fires_on_stale_processing_mutation(engine):
    with Session(engine) as session:
        _add_idempotency(
            session,
            status="processing",
            resource_type="vault_transaction",
            created_at=NOW - timedelta(minutes=10),
            completed_at=None,
            key="partial-1",
        )
        session.commit()

    report = _report(engine)
    assert "IDEMPOTENCY_PARTIAL" in _codes(report)


def test_idempotency_partial_fires_on_realistic_empty_resource_type(engine):
    """WS4 review regression: a genuinely interrupted op is ``processing`` with
    an EMPTY ``resource_type`` (the completion writer sets resource_type only at
    completion). This MUST fire -- it is the exact real-world partial state."""
    with Session(engine) as session:
        _add_idempotency(
            session,
            status="processing",
            resource_type="",
            created_at=NOW - timedelta(minutes=10),
            completed_at=None,
            key="partial-empty-1",
        )
        session.commit()

    assert "IDEMPOTENCY_PARTIAL" in _codes(_report(engine))


def test_idempotency_partial_absent_when_recent_or_completed(engine):
    with Session(engine) as session:
        # Recent: still legitimately in flight.
        _add_idempotency(
            session,
            status="processing",
            resource_type="",
            created_at=NOW - timedelta(seconds=30),
            completed_at=None,
            key="recent-1",
        )
        # Completed: reached a terminal state, so not partial.
        _add_idempotency(
            session,
            status="completed",
            resource_type="vault_transaction",
            created_at=NOW - timedelta(minutes=10),
            completed_at=NOW - timedelta(minutes=9),
            key="completed-1",
        )
        session.commit()

    assert "IDEMPOTENCY_PARTIAL" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# AUDIT_MISSING_FOR_MUTATION
# ---------------------------------------------------------------------------


def _add_override(session: Session, *, flag_name: str, enabled: bool, key: str) -> FeatureFlagOverride:
    override = FeatureFlagOverride(
        flag_name=flag_name,
        subject_type="global",
        subject_id="*",
        enabled=enabled,
        created_by="0x" + "ad" * 20,
        idempotency_key=key,
    )
    session.add(override)
    session.flush()
    return override


def test_audit_missing_fires_when_override_has_no_audit_event(engine):
    with Session(engine) as session:
        _add_override(session, flag_name="paper_deposits", enabled=False, key="ffo-1")
        session.commit()

    report = _report(engine)
    assert "AUDIT_MISSING_FOR_MUTATION" in _codes(report)


def test_audit_missing_absent_when_override_is_audited(engine):
    with Session(engine) as session:
        override = _add_override(
            session, flag_name="paper_deposits", enabled=False, key="ffo-1"
        )
        session.add(
            AuditEvent(
                action="feature_flag.override",
                resource_type="feature_flag_override",
                resource_id=str(override.id),
                actor_type="admin",
            )
        )
        session.commit()

    assert "AUDIT_MISSING_FOR_MUTATION" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# LIVE_EXECUTION_ENABLED
# ---------------------------------------------------------------------------


def test_live_execution_fires_on_enabled_setting(engine):
    with Session(engine) as session:
        _add_vault(session, name="Empty")
        session.commit()

    settings = _clean_settings()
    settings.restricted_live_enabled = True
    report = _report(engine, settings=settings)
    assert "LIVE_EXECUTION_ENABLED" in _codes(report)
    assert report.ok is False


def test_live_execution_fires_on_enabled_live_override(engine):
    with Session(engine) as session:
        _add_override(session, flag_name="restricted_live", enabled=True, key="live-1")
        session.commit()

    # Audit the override so only the live finding fires.
    with Session(engine) as session:
        override = session.exec(select(FeatureFlagOverride)).one()
        session.add(
            AuditEvent(
                action="feature_flag.override",
                resource_type="feature_flag_override",
                resource_id=str(override.id),
                actor_type="admin",
            )
        )
        session.commit()

    report = _report(engine)
    assert "LIVE_EXECUTION_ENABLED" in _codes(report)


def test_live_execution_absent_when_all_disabled(engine):
    with Session(engine) as session:
        _add_vault(session, name="Empty")
        session.commit()

    assert "LIVE_EXECUTION_ENABLED" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# HWM_INCONSISTENT
# ---------------------------------------------------------------------------


def _add_accrual(
    session: Session,
    vault: Vault,
    *,
    starting_hwm: str,
    new_hwm: str,
    status: str = "settled",
    reversal_of_id: int | None = None,
    period_key: str = "",
) -> None:
    session.add(
        FeeAccrual(
            vault_id=vault.id,
            agent_id=1,
            period_key=period_key,
            period_start=NOW - timedelta(days=30),
            period_end=NOW,
            starting_high_water_mark=q(Decimal(starting_hwm)),
            new_high_water_mark=q(Decimal(new_hwm)),
            status=status,
            reversal_of_id=reversal_of_id,
        )
    )


def test_hwm_inconsistent_fires_when_hwm_decreases(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="HwmDown")
        _add_accrual(session, vault, starting_hwm="2", new_hwm="1")
        session.commit()

    report = _report(engine)
    assert "HWM_INCONSISTENT" in _codes(report)
    assert report.ok is False


def test_hwm_inconsistent_absent_when_monotonic(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="HwmUp")
        _add_accrual(session, vault, starting_hwm="2", new_hwm="3")
        # A reversal row that decreases HWM is deliberately ignored.
        _add_accrual(
            session, vault, starting_hwm="5", new_hwm="1", status="reversal",
            reversal_of_id=1,
        )
        session.commit()

    assert "HWM_INCONSISTENT" not in _codes(_report(engine))


# ---------------------------------------------------------------------------
# run_integrity writes nothing
# ---------------------------------------------------------------------------


def test_run_integrity_performs_no_writes(engine):
    with Session(engine) as session:
        vault = _add_vault(session, name="Drifted", cash="0")
        _completed_deposit(session, vault, amount="1000", key="seed-1")
        _add_override(session, flag_name="paper_deposits", enabled=False, key="ffo-1")
        _add_idempotency(
            session,
            status="processing",
            resource_type="vault_transaction",
            created_at=NOW - timedelta(minutes=10),
            completed_at=None,
            key="partial-1",
        )
        session.commit()

    with Session(engine) as session:
        with count_queries(session) as counter:
            run_integrity(session, settings=_clean_settings(), now=NOW)
        # No DML reached the engine.
        offending = [
            stmt
            for stmt in counter.statements
            if stmt.lstrip()[:6].upper() in {"INSERT", "UPDATE", "DELETE"}
        ]
        assert offending == [], offending
        # And the session has no pending changes to flush.
        assert len(session.new) == 0
        assert len(session.dirty) == 0
        assert len(session.deleted) == 0
