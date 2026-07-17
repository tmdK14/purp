from datetime import datetime, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.config import settings
from app.models import (
    TrackedWallet, WalletCohort, WalletCohortMember, WalletPositionSnapshot,
    WalletScore, WalletSnapshot,
)
from app.services.vault_selection import rank_candidate_coins
from app.services.wallet_store import eligible_cohort_positions


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


def _cohort(session):
    cohort = WalletCohort(slug="top", name="Top", min_skill_score=50.0, min_observations=2)
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    return cohort


def _wallet(session, cohort, *, skill, positions, ts, equity=100_000.0, observations=10):
    wallet = TrackedWallet(venue_slug="hyperliquid", address=f"0x{skill:040x}")
    session.add(wallet)
    session.commit()
    session.refresh(wallet)
    session.add(WalletCohortMember(cohort_id=cohort.id, wallet_id=wallet.id))
    session.add(WalletScore(
        wallet_id=wallet.id, skill_score=skill, eligible=True, observations=observations,
    ))
    session.add(WalletSnapshot(wallet_id=wallet.id, timestamp=ts, account_value_usd=equity))
    for coin, signed_size, notional in positions:
        session.add(WalletPositionSnapshot(
            wallet_id=wallet.id, timestamp=ts, coin=coin,
            signed_size=signed_size, notional_usd=notional,
        ))
    session.commit()
    return wallet


def _cover(session, cohort, coin, ts, notional=50_000):
    """Seed enough comparably-weighted wallets to clear the effective-voices gate."""
    for skill in (70, 80, 85, 90):
        _wallet(session, cohort, skill=skill, ts=ts, positions=[(coin, 1, notional)])


def _row(coin, **overrides):
    row = {
        "base_asset": coin, "venue_slug": "hyperliquid", "market_id": f"hyperliquid:{coin}",
        "price": 100.0, "spread_bps": 2.0, "liquidity_score": 80.0,
        "interest_score": 60.0, "stale": False,
    }
    row.update(overrides)
    return row


def test_positions_are_grouped_by_coin_from_the_newest_observation():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=80, ts=ts, positions=[("BTC", 1, 50_000), ("ETH", -1, 20_000)])
        coverage = eligible_cohort_positions(session, cohort)
        assert set(coverage) == {"BTC", "ETH"}
        assert coverage["ETH"][0]["signed_size"] == -1


def test_a_wallet_votes_only_with_its_highest_conviction_positions():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=80, ts=ts, positions=[
            ("BTC", 1, 50_000), ("ETH", 1, 40_000), ("SOL", 1, 30_000), ("DOGE", 1, 100),
        ])
        coverage = eligible_cohort_positions(session, cohort, max_votes=3)
        assert set(coverage) == {"BTC", "ETH", "SOL"}


def test_a_basis_book_cannot_outvote_a_focused_trader_on_breadth():
    # The live seed set contains a wallet short 169 coins at ~1% of equity each.
    # Uncapped it casts 169 near-full votes; capped it speaks with its top few.
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        book = [(f"C{i}", -1, 1_000) for i in range(40)]
        _wallet(session, cohort, skill=80, ts=ts, positions=book, equity=100_000)
        coverage = eligible_cohort_positions(session, cohort, max_votes=3)
        assert len(coverage) == 3, "a wide book must not vote on every coin it holds"
        uncapped = eligible_cohort_positions(session, cohort, max_votes=999)
        assert len(uncapped) == 40


def test_the_vote_cap_defaults_to_the_configured_value():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=80, ts=ts, positions=[
            (f"C{i}", 1, 10_000 - i) for i in range(8)
        ])
        assert len(eligible_cohort_positions(session, cohort)) == settings.wallet_max_votes


def test_a_wallet_below_the_skill_gate_contributes_no_coverage():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=10, ts=ts, positions=[("BTC", 1, 50_000)])
        assert eligible_cohort_positions(session, cohort) == {}


def test_a_wallet_short_of_the_observation_floor_contributes_no_coverage():
    # The cold start is deliberate: skill measured over one sighting is noise.
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=80, ts=ts, observations=1, positions=[("BTC", 1, 50_000)])
        assert eligible_cohort_positions(session, cohort) == {}


def test_a_coin_without_enough_voices_is_not_listable():
    # One whale liking a coin is not a cohort consensus, so it never gets a vault.
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _wallet(session, cohort, skill=90, ts=ts, positions=[("DOGE", 1, 50_000)])
        assert rank_candidate_coins(session, cohort, [_row("DOGE")]) == []


def test_a_hot_feed_coin_the_cohort_ignores_is_never_listed():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _cover(session, cohort, "BTC", ts)
        rows = [_row("BTC", interest_score=10.0), _row("PEPE", interest_score=99.0)]
        ranked = rank_candidate_coins(session, cohort, rows)
        assert [item["coin"] for item in ranked] == ["BTC"]


def test_a_covered_coin_without_a_priced_venue_is_not_listable():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _cover(session, cohort, "BTC", ts)
        assert rank_candidate_coins(session, cohort, [_row("BTC", stale=True)]) == []


def test_ranking_routes_each_coin_to_its_cheapest_venue():
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _cover(session, cohort, "BTC", ts)
        rows = [
            _row("BTC", venue_slug="hyperliquid", spread_bps=9.0),
            _row("BTC", venue_slug="lighter", spread_bps=1.0),
        ]
        ranked = rank_candidate_coins(session, cohort, rows)
        assert ranked[0]["venue_slug"] == "lighter"
        assert ranked[0]["execution_cost_bps"] == 2.5


def test_ranking_reads_feed_interest_from_the_coin_not_the_routed_venue():
    # A coin hot on one venue but cheapest to fill on a quiet one must keep its
    # feed interest: ticker potential and execution venue are separate decisions.
    with Session(_engine()) as session:
        cohort = _cohort(session)
        ts = datetime.now(timezone.utc)
        _cover(session, cohort, "BTC", ts)
        rows = [
            _row("BTC", venue_slug="hyperliquid", spread_bps=9.0, interest_score=95.0),
            _row("BTC", venue_slug="lighter", spread_bps=1.0, interest_score=5.0),
        ]
        ranked = rank_candidate_coins(session, cohort, rows)
        assert ranked[0]["venue_slug"] == "lighter"  # still routed on execution
        assert ranked[0]["interest_score"] == 95.0   # but ranked on the coin


def test_the_vault_cap_is_configurable_and_defaults_to_ten():
    assert settings.vault_max_count == 10
