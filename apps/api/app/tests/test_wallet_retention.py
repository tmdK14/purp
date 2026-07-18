from datetime import datetime, timedelta, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, func, select

from app.models import (
    TrackedWallet, WalletPositionSnapshot, WalletScore, WalletSnapshot,
)
from app.services.retention import prune_wallet_history, prune_wallet_scores


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


def _wallet(session, addr="0x" + "1" * 40):
    w = TrackedWallet(venue_slug="hyperliquid", address=addr)
    session.add(w)
    session.commit()
    session.refresh(w)
    return w


def test_scores_are_pruned_to_the_latest_per_wallet():
    with Session(_engine()) as session:
        w1, w2 = _wallet(session, "0x" + "a" * 40), _wallet(session, "0x" + "b" * 40)
        now = datetime.now(timezone.utc)
        for w, best in ((w1, 90.0), (w2, 55.0)):
            for i in range(5):
                session.add(WalletScore(
                    wallet_id=w.id, timestamp=now - timedelta(hours=5 - i),
                    skill_score=best if i == 4 else 10.0,
                ))
        session.commit()
        removed = prune_wallet_scores(session)
        assert removed == 8  # 5 each, 1 kept each
        remaining = session.exec(select(WalletScore)).all()
        assert {s.wallet_id: s.skill_score for s in remaining} == {w1.id: 90.0, w2.id: 55.0}


def test_history_prune_keeps_at_least_min_observations():
    # A wallet with exactly min_keep observations, all old, must lose none.
    with Session(_engine()) as session:
        w = _wallet(session)
        old = datetime.now(timezone.utc) - timedelta(days=400)
        for i in range(24):
            ts = old + timedelta(hours=i)
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=ts, account_value_usd=1000))
            session.add(WalletPositionSnapshot(
                wallet_id=w.id, timestamp=ts, coin="BTC", signed_size=1, notional_usd=500,
            ))
        session.commit()
        removed = prune_wallet_history(session, keep_days=120, min_keep=24)
        assert removed == 0
        assert session.exec(select(func.count(WalletSnapshot.id))).one() == 24


def test_history_prune_drops_rows_outside_the_window_above_the_floor():
    with Session(_engine()) as session:
        w = _wallet(session)
        now = datetime.now(timezone.utc)
        # 10 recent (inside window) + 30 old (outside window). min_keep=24 means the
        # 24 newest are protected; of the 30 old ones, 14 fall outside both bounds.
        for i in range(30):
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=now - timedelta(days=200 + i), account_value_usd=1000))
        for i in range(10):
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=now - timedelta(days=i), account_value_usd=1000))
        session.commit()
        removed = prune_wallet_history(session, keep_days=120, min_keep=24)
        # 40 total, 24 newest kept, and none inside 120d dropped: 40 - 24 = 16 removed.
        assert session.exec(select(func.count(WalletSnapshot.id))).one() == 24
        assert removed == 16


def test_history_prune_is_disabled_when_keep_days_is_zero():
    with Session(_engine()) as session:
        w = _wallet(session)
        now = datetime.now(timezone.utc)
        for i in range(100):
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=now - timedelta(days=500 + i), account_value_usd=1000))
        session.commit()
        assert prune_wallet_history(session, keep_days=0, min_keep=24) == 0
        assert session.exec(select(func.count(WalletSnapshot.id))).one() == 100


def test_positions_are_pruned_alongside_their_snapshots():
    with Session(_engine()) as session:
        w = _wallet(session)
        now = datetime.now(timezone.utc)
        for i in range(30):
            ts = now - timedelta(days=200 + i)
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=ts, account_value_usd=1000))
            session.add(WalletPositionSnapshot(wallet_id=w.id, timestamp=ts, coin="BTC", signed_size=1, notional_usd=500))
        for i in range(24):
            ts = now - timedelta(hours=i)
            session.add(WalletSnapshot(wallet_id=w.id, timestamp=ts, account_value_usd=1000))
            session.add(WalletPositionSnapshot(wallet_id=w.id, timestamp=ts, coin="BTC", signed_size=1, notional_usd=500))
        session.commit()
        prune_wallet_history(session, keep_days=120, min_keep=24)
        # 54 obs, 24 newest protected → 30 old snapshots and their 30 positions gone.
        assert session.exec(select(func.count(WalletSnapshot.id))).one() == 24
        assert session.exec(select(func.count(WalletPositionSnapshot.id))).one() == 24
