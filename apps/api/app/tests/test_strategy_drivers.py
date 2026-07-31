from datetime import datetime, timedelta, timezone

from sqlalchemy import insert as sa_insert
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.models import (
    PaperVault, StrategyListing, TrackedWallet, WalletCohort, WalletCohortMember,
    WalletPositionSnapshot, WalletScore, WalletSnapshot,
)
from app.services.marketplace import strategy_drivers
from app.services.wallet_store import latest_scores


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


# PaperVault is archived read-only: once the ORM archival guard is registered
# anywhere in the pytest process it refuses ORM inserts of it. The pre-existing
# vault row is seeded with a Core ``insert()`` (the flush guard never sees a Core
# statement). StrategyListing / WalletCohort are not archived and stay on the ORM.
def _add_paper_vault(session, *, slug, coin, cohort_id) -> int:
    result = session.execute(
        sa_insert(PaperVault.__table__).values(
            slug=slug, name=coin, coin=coin, cohort_id=cohort_id,
        )
    )
    session.commit()
    return int(result.inserted_primary_key[0])


def _setup(session):
    cohort = WalletCohort(slug="top", name="Top", min_skill_score=50, min_observations=2)
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    vault_id = _add_paper_vault(session, slug="btc", coin="BTC", cohort_id=cohort.id)
    listing = StrategyListing(slug="btc", name="BTC", paper_vault_id=vault_id)
    session.add(listing)
    session.commit()
    session.refresh(listing)
    return cohort, vault_id, listing


def _wallet(session, cohort, addr, *, skill, enabled=True):
    w = TrackedWallet(venue_slug="hyperliquid", address=addr)
    session.add(w)
    session.commit()
    session.refresh(w)
    session.add(WalletCohortMember(cohort_id=cohort.id, wallet_id=w.id, enabled=enabled))
    session.add(WalletScore(wallet_id=w.id, skill_score=skill, eligible=True, observations=30))
    session.commit()
    return w


def test_latest_scores_returns_only_the_newest_row_per_wallet():
    with Session(_engine()) as session:
        w = TrackedWallet(venue_slug="hyperliquid", address="0x" + "1" * 40)
        session.add(w)
        session.commit()
        session.refresh(w)
        now = datetime.now(timezone.utc)
        session.add(WalletScore(wallet_id=w.id, timestamp=now - timedelta(hours=2), skill_score=10))
        session.add(WalletScore(wallet_id=w.id, timestamp=now - timedelta(hours=1), skill_score=55))
        session.add(WalletScore(wallet_id=w.id, timestamp=now, skill_score=90))
        session.commit()
        scores = latest_scores(session)
        assert set(scores) == {w.id}
        assert scores[w.id].skill_score == 90


def test_drivers_report_each_positioned_wallet_ranked_by_skill():
    with Session(_engine()) as session:
        cohort, vault, listing = _setup(session)
        now = datetime.now(timezone.utc)
        for addr, skill, notional in [("0x" + "a" * 40, 70, 30_000), ("0x" + "b" * 40, 90, 50_000)]:
            w = _wallet(session, cohort, addr, skill=skill)
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=now, account_value_usd=100_000))
            session.add(WalletPositionSnapshot(
                wallet_id=w.id, timestamp=now, coin="BTC", signed_size=1, notional_usd=notional,
            ))
        session.commit()
        drivers = strategy_drivers(session, listing)
        assert [d["skill_score"] for d in drivers] == [90, 70]  # highest skill first
        assert drivers[0]["side"] == "long"
        assert drivers[0]["conviction"] == 0.5


def test_a_stale_position_from_an_earlier_observation_is_excluded():
    # The wallet's latest snapshot has no BTC position (it went flat); an older BTC
    # position must not be reported as if still held.
    with Session(_engine()) as session:
        cohort, vault, listing = _setup(session)
        now = datetime.now(timezone.utc)
        w = _wallet(session, cohort, "0x" + "c" * 40, skill=80)
        session.add(WalletSnapshot(wallet_id=w.id, timestamp=now - timedelta(hours=1), account_value_usd=100_000))
        session.add(WalletPositionSnapshot(
            wallet_id=w.id, timestamp=now - timedelta(hours=1), coin="BTC", signed_size=1, notional_usd=40_000,
        ))
        # Newer account snapshot with no BTC position row.
        session.add(WalletSnapshot(wallet_id=w.id, timestamp=now, account_value_usd=100_000))
        session.commit()
        assert strategy_drivers(session, listing) == []


def test_disabled_cohort_members_do_not_drive():
    with Session(_engine()) as session:
        cohort, vault, listing = _setup(session)
        now = datetime.now(timezone.utc)
        w = _wallet(session, cohort, "0x" + "d" * 40, skill=80, enabled=False)
        session.add(WalletSnapshot(wallet_id=w.id, timestamp=now, account_value_usd=100_000))
        session.add(WalletPositionSnapshot(
            wallet_id=w.id, timestamp=now, coin="BTC", signed_size=-1, notional_usd=20_000,
        ))
        session.commit()
        assert strategy_drivers(session, listing) == []
