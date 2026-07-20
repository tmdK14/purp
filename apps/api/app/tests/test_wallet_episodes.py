from datetime import datetime, timedelta, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.models import TrackedWallet, WalletFillEvent, WalletTradeEpisode
from app.services.wallet_episodes import record_wallet_fills
from app.services.wallet_scoring import (
    cluster_position_vectors, consensus_target, leverage_safety, score_copyability,
)


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _fill(*, fill_id: str, at: datetime, side: str, price: float, size: float, start: float):
    return {
        "venue_fill_id": fill_id,
        "coin": "BTC",
        "side": side,
        "price": price,
        "size": size,
        "start_position": start,
        "end_position": start + (size if side == "buy" else -size),
        "source_event_at": at,
    }


def test_fill_events_become_one_delayed_copy_episode_and_are_idempotent():
    engine = _engine()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with Session(engine) as session:
        wallet = TrackedWallet(
            venue_slug="hyperliquid", address="0x" + "1" * 40,
            first_observed_at=start - timedelta(minutes=1),
        )
        session.add(wallet)
        session.commit()
        session.refresh(wallet)
        fills = [
            _fill(fill_id="open", at=start, side="buy", price=100, size=1, start=0),
            _fill(fill_id="close", at=start + timedelta(hours=2), side="sell", price=120, size=1, start=1),
        ]
        assert record_wallet_fills(
            session, wallet, fills, observed_prices={"BTC": 110},
            ingested_at=start + timedelta(hours=3), execution_cost_bps=8,
        ) == 2
        assert record_wallet_fills(session, wallet, fills) == 0

        events = session.exec(select(WalletFillEvent)).all()
        episodes = session.exec(select(WalletTradeEpisode)).all()
        assert len(events) == 2
        assert len(episodes) == 1
        episode = episodes[0]
        assert episode.status == "completed"
        assert episode.source_return_pct == 20
        # Both source decisions arrived in one delayed poll, so Purp cannot claim
        # the source's 20% move; it gets two adverse paper fills near the same mid.
        assert episode.copy_return_pct < 0
        assert episode.source_open_at < episode.open_ingested_at
        assert episode.decision_at == episode.simulated_entry_at


def test_scaling_into_a_position_reaverages_entry_and_still_completes():
    """A wallet that adds to an open position must not break episode rebuilding.

    Regression: the re-average branch referenced `state`, the loop variable of a
    later loop, instead of the open episode `current`. Every wallet that scaled
    into a position raised UnboundLocalError inside record_wallet_fills, so no
    episode was ever written -- production sat at zero completed episodes for
    every tracked wallet, which starved vault eligibility entirely.
    """
    engine = _engine()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with Session(engine) as session:
        wallet = TrackedWallet(
            venue_slug="hyperliquid", address="0x" + "2" * 40,
            first_observed_at=start - timedelta(minutes=1),
        )
        session.add(wallet)
        session.commit()
        session.refresh(wallet)
        fills = [
            _fill(fill_id="open", at=start, side="buy", price=100, size=1, start=0),
            _fill(fill_id="add", at=start + timedelta(hours=1), side="buy", price=200, size=1, start=1),
            _fill(fill_id="close", at=start + timedelta(hours=2), side="sell", price=300, size=2, start=2),
        ]
        assert record_wallet_fills(
            session, wallet, fills, observed_prices={"BTC": 150},
            ingested_at=start + timedelta(hours=3), execution_cost_bps=8,
        ) == 3

        episodes = session.exec(select(WalletTradeEpisode)).all()
        assert len(episodes) == 1
        episode = episodes[0]
        assert episode.status == "completed"
        # Size-weighted entry across both buys: (100*1 + 200*1) / 2.
        assert episode.source_entry_price == 150
        assert episode.source_return_pct == 100


def test_copyability_needs_independent_history_and_positive_lower_bound():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    profitable = [
        {
            "coin": ["BTC", "ETH", "SOL"][i % 3],
            "opened_at": base + timedelta(days=i),
            "copy_return_pct": 1.0,
            "copy_alpha_pct": 1.0,
            "delay_seconds": 5,
        }
        for i in range(20)
    ]
    qualified = score_copyability(
        profitable, min_episodes=20, min_active_days=14, min_assets=3
    )
    assert qualified["eligible"] is True
    assert qualified["copy_alpha_lcb_pct"] > 0

    snapshots_disguised_as_one_trade = profitable[:1] * 24
    rejected = score_copyability(
        snapshots_disguised_as_one_trade,
        min_episodes=20, min_active_days=14, min_assets=3,
    )
    assert rejected["eligible"] is False
    assert rejected["active_days"] == 1


def test_coin_specialist_can_qualify_only_for_its_coin():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    episodes = [
        {
            "coin": "BTC", "opened_at": base + timedelta(days=i),
            "copy_return_pct": 0.8, "copy_alpha_pct": 0.8, "delay_seconds": 10,
        }
        for i in range(20)
    ]
    assert score_copyability(episodes, coin="BTC")["eligible"] is True
    assert score_copyability(episodes, min_assets=3)["eligible"] is False


def test_behavioral_cluster_counts_as_one_voice_and_leverage_is_penalized():
    clusters = cluster_position_vectors({
        1: {"BTC": 0.6, "ETH": 0.4},
        2: {"BTC": 0.61, "ETH": 0.39},
        3: {"BTC": -0.4, "SOL": 0.6},
    })
    assert clusters[1] == clusters[2]
    assert clusters[3] != clusters[1]

    assert leverage_safety({"leverage": 10}) < leverage_safety({"leverage": 2})

    positions = [
        {
            "wallet_id": wallet_id, "cluster_id": clusters[wallet_id],
            "copyability_score": 80, "score_confidence": 1,
            "account_value_usd": 100, "notional_usd": 100,
            "portfolio_commitment": 1, "independence_factor": 0.5 if wallet_id < 3 else 1,
            "visibility_confidence": 1, "freshness": 1, "leverage_safety": 1,
            "signed_size": 1,
        }
        for wallet_id in (1, 2, 3)
    ]
    signal = consensus_target(positions, min_effective_voices=1)
    assert signal["contributing_wallets"] == 3
    assert signal["independent_clusters"] == 2

