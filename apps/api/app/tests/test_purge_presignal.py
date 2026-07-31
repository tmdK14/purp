from datetime import datetime, timedelta, timezone

from sqlalchemy import insert as sa_insert
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.models import (
    PaperVault, PaperVaultSnapshot, TrackedWallet, WalletCohort, WalletSnapshot,
)
from app.services.wallet_store import purge_presignal_vault_history


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


# PaperVault / PaperVaultSnapshot are archived read-only: once the ORM archival
# guard is registered anywhere in the pytest process it refuses ORM inserts of
# them. These pre-existing archival rows are seeded with Core ``insert()`` (the
# flush guard never sees a Core statement). WalletCohort is not archived and
# stays on the ORM.
def _vault(session) -> int:
    cohort = WalletCohort(slug="top", name="Top")
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    result = session.execute(
        sa_insert(PaperVault.__table__).values(
            slug="btc", name="BTC", coin="BTC", cohort_id=cohort.id,
        )
    )
    session.commit()
    return int(result.inserted_primary_key[0])


def _mark(session, vault_id, ts, **overrides):
    row = dict(
        vault_id=vault_id, timestamp=ts, price=100.0, raw_verdict=0.0,
        target_allocation=0.0, effective_voices=0.0, contributing_wallets=0,
    )
    row.update(overrides)
    session.execute(sa_insert(PaperVaultSnapshot.__table__).values(**row))
    session.commit()


def _observe(session, ts):
    wallet = TrackedWallet(venue_slug="hyperliquid", address="0x" + "1" * 40)
    session.add(wallet)
    session.commit()
    session.refresh(wallet)
    session.add(WalletSnapshot(wallet_id=wallet.id, timestamp=ts, account_value_usd=1000.0))
    session.commit()


def test_refuses_to_purge_before_any_wallet_is_observed():
    # Every snapshot would qualify and the gap would just re-accrue; worse, this
    # would silently wipe history on a deployment whose seeds failed to load.
    with Session(_engine()) as session:
        vault = _vault(session)
        _mark(session, vault, datetime.now(timezone.utc))
        result = purge_presignal_vault_history(session)
        assert result["ok"] is False
        assert result["deleted"] == 0
        assert session.exec(select(PaperVaultSnapshot)).all()


def test_marks_before_the_first_observation_are_removed():
    with Session(_engine()) as session:
        vault = _vault(session)
        start = datetime.now(timezone.utc) - timedelta(hours=16)
        for hour in range(4):
            _mark(session, vault, start + timedelta(hours=hour))
        _observe(session, start + timedelta(hours=10))
        result = purge_presignal_vault_history(session)
        assert result["ok"] is True
        assert result["deleted"] == 4
        assert result["vaults_affected"] == [vault]
        assert session.exec(select(PaperVaultSnapshot)).all() == []


def test_marks_after_the_first_observation_are_preserved():
    # A real cash verdict has a cohort behind it and must survive, even though it
    # looks identical to a no-signal mark on the snapshot row alone.
    with Session(_engine()) as session:
        vault = _vault(session)
        start = datetime.now(timezone.utc) - timedelta(hours=16)
        _mark(session, vault, start)
        _observe(session, start + timedelta(hours=1))
        _mark(session, vault, start + timedelta(hours=2), effective_voices=4.0,
              contributing_wallets=5, target_allocation=-0.6)
        result = purge_presignal_vault_history(session)
        assert result["deleted"] == 1
        assert result["snapshots_remaining"] == 1
        survivor = session.exec(select(PaperVaultSnapshot)).one()
        assert survivor.contributing_wallets == 5


def test_purging_twice_is_a_no_op():
    with Session(_engine()) as session:
        vault = _vault(session)
        start = datetime.now(timezone.utc) - timedelta(hours=16)
        _mark(session, vault, start)
        _observe(session, start + timedelta(hours=1))
        assert purge_presignal_vault_history(session)["deleted"] == 1
        assert purge_presignal_vault_history(session)["deleted"] == 0
