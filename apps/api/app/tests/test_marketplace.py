from datetime import datetime, timedelta, timezone

from sqlalchemy import insert as sa_insert
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.models import (
    PaperVault, PaperVaultSnapshot, StrategyFeeAccrual, StrategyListing, WalletCohort,
)
from app.services.marketplace import (
    cached_strategy_metrics, fee_amount, refresh_strategy_metrics_cache,
    strategy_metrics, strategy_metrics_batch, strategy_metrics_cache_age_seconds,
)


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


# Plan 1 Task 5D: PaperVault / PaperVaultSnapshot are archived, so the ORM
# archival guard refuses ORM inserts of them once it is registered (which any
# test importing it does, process-wide). These tests seed the frozen estate with
# Core ``insert()`` -- the flush guard never sees a Core statement -- exactly as
# rows written before the freeze would exist. StrategyListing is not archived
# and is still inserted through the ORM.
def _add_paper_vault(session: Session, *, slug: str, coin: str) -> int:
    result = session.execute(
        sa_insert(PaperVault.__table__).values(
            slug=slug, name=coin, coin=coin, cohort_id=1,
        )
    )
    session.commit()
    return int(result.inserted_primary_key[0])


def _add_snapshot(session: Session, vault_id: int, **values) -> None:
    session.execute(sa_insert(PaperVaultSnapshot.__table__).values(vault_id=vault_id, **values))
    session.commit()


def test_fee_amount_is_bps_based():
    assert fee_amount(1_000_000, 2) == 200


def test_marketplace_metrics_show_drawdown_benchmark_turnover_and_fees():
    with Session(_engine()) as session:
        cohort = WalletCohort(slug="top", name="Top")
        session.add(cohort)
        session.commit()
        session.refresh(cohort)
        vault_id = _add_paper_vault(session, slug="btc", coin="BTC")
        listing = StrategyListing(
            slug="btc-smart", name="BTC Smart", paper_vault_id=vault_id,
            execution_fee_bps=2, performance_fee_bps=1000,
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        start = datetime.now(timezone.utc) - timedelta(days=10)
        _add_snapshot(session, vault_id, timestamp=start, price=100, raw_verdict=0.5,
                      target_allocation=0.5, effective_voices=4, contributing_wallets=5,
                      nav=100, hold_nav=100, turnover=0.5)
        _add_snapshot(session, vault_id, timestamp=start + timedelta(days=5), price=90, raw_verdict=-0.2,
                      target_allocation=-0.2, effective_voices=4, contributing_wallets=5,
                      nav=90, hold_nav=90, turnover=0.7)
        _add_snapshot(session, vault_id, timestamp=start + timedelta(days=10), price=110, raw_verdict=0,
                      target_allocation=0, effective_voices=2, contributing_wallets=5,
                      nav=110, hold_nav=110, turnover=0.2)
        session.add(StrategyFeeAccrual(strategy_id=listing.id, fee_type="execution",
                                       basis_usd=100_000, rate_bps=2, amount_usd=20))
        session.commit()

        result = strategy_metrics(session, listing)
        assert result["return_pct"] == 10
        assert result["vs_hold_pct"] == 0
        assert result["max_drawdown_pct"] == 10
        assert result["turnover"] == 1.4
        assert result["fees"]["accrued_usd"] == 20
        assert result["paper"] is True
        assert "paper" in result["disclaimer"].lower()


def test_batch_metrics_match_individual_metrics_for_multiple_vaults():
    with Session(_engine()) as session:
        cohort = WalletCohort(slug="top", name="Top")
        session.add(cohort)
        session.commit()
        session.refresh(cohort)

        listings = []
        start = datetime.now(timezone.utc) - timedelta(days=2)
        for coin, nav in (("BTC", 110.0), ("ETH", 95.0)):
            vault_id = _add_paper_vault(session, slug=coin.lower(), coin=coin)
            # Archival excludes paper listings from the consumer read model, so
            # to exercise the batch/cache path these live listings are promoted.
            listing = StrategyListing(
                slug=f"{coin.lower()}-smart", name=f"{coin} Smart",
                paper_vault_id=vault_id, status="guarded_live",
            )
            session.add(listing)
            session.commit()
            session.refresh(listing)
            _add_snapshot(session, vault_id, timestamp=start, price=100,
                          raw_verdict=0.5, target_allocation=0.5,
                          effective_voices=4, contributing_wallets=5,
                          nav=100, hold_nav=100)
            _add_snapshot(session, vault_id, timestamp=start + timedelta(days=2),
                          price=nav, raw_verdict=0.5, target_allocation=0.5,
                          effective_voices=4, contributing_wallets=5,
                          nav=nav, hold_nav=nav)
            listings.append(listing)
        session.commit()

        batch = strategy_metrics_batch(session, listings)
        individual = [strategy_metrics(session, listing) for listing in listings]

        assert batch == individual
        assert [row["coin"] for row in batch] == ["BTC", "ETH"]

        refreshed = refresh_strategy_metrics_cache(session)
        cached = cached_strategy_metrics()
        assert cached == refreshed
        assert cached is not refreshed
        assert strategy_metrics_cache_age_seconds() is not None

        # Sorting/filtering a request-local copy must not mutate the shared cache.
        cached.clear()
        assert len(cached_strategy_metrics()) == 2


def test_paper_listings_are_excluded_from_the_read_model():
    """Archival: a paper strategy's simulated performance never reaches the
    consumer read model, even though its metrics are still computable directly."""
    with Session(_engine()) as session:
        vault_id = _add_paper_vault(session, slug="sol", coin="SOL")
        paper = StrategyListing(
            slug="sol-smart", name="SOL Smart", paper_vault_id=vault_id,
            status="paper",
        )
        session.add(paper)
        session.commit()

        assert refresh_strategy_metrics_cache(session) == []
