from datetime import datetime, timedelta, timezone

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


def test_fee_amount_is_bps_based():
    assert fee_amount(1_000_000, 2) == 200


def test_marketplace_metrics_show_drawdown_benchmark_turnover_and_fees():
    with Session(_engine()) as session:
        cohort = WalletCohort(slug="top", name="Top")
        session.add(cohort)
        session.commit()
        session.refresh(cohort)
        vault = PaperVault(slug="btc", name="BTC", coin="BTC", cohort_id=cohort.id)
        session.add(vault)
        session.commit()
        session.refresh(vault)
        listing = StrategyListing(
            slug="btc-smart", name="BTC Smart", paper_vault_id=vault.id,
            execution_fee_bps=2, performance_fee_bps=1000,
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        start = datetime.now(timezone.utc) - timedelta(days=10)
        session.add_all([
            PaperVaultSnapshot(vault_id=vault.id, timestamp=start, price=100, raw_verdict=0.5,
                               target_allocation=0.5, effective_voices=4, contributing_wallets=5,
                               nav=100, hold_nav=100, turnover=0.5),
            PaperVaultSnapshot(vault_id=vault.id, timestamp=start + timedelta(days=5), price=90, raw_verdict=-0.2,
                               target_allocation=-0.2, effective_voices=4, contributing_wallets=5,
                               nav=90, hold_nav=90, turnover=0.7),
            PaperVaultSnapshot(vault_id=vault.id, timestamp=start + timedelta(days=10), price=110, raw_verdict=0,
                               target_allocation=0, effective_voices=2, contributing_wallets=5,
                               nav=110, hold_nav=110, turnover=0.2),
            StrategyFeeAccrual(strategy_id=listing.id, fee_type="execution", basis_usd=100_000,
                               rate_bps=2, amount_usd=20),
        ])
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
            vault = PaperVault(
                slug=coin.lower(), name=coin, coin=coin, cohort_id=cohort.id,
            )
            session.add(vault)
            session.commit()
            session.refresh(vault)
            listing = StrategyListing(
                slug=f"{coin.lower()}-smart", name=f"{coin} Smart",
                paper_vault_id=vault.id,
            )
            session.add(listing)
            session.commit()
            session.refresh(listing)
            session.add_all([
                PaperVaultSnapshot(
                    vault_id=vault.id, timestamp=start, price=100,
                    raw_verdict=0.5, target_allocation=0.5,
                    effective_voices=4, contributing_wallets=5,
                    nav=100, hold_nav=100,
                ),
                PaperVaultSnapshot(
                    vault_id=vault.id, timestamp=start + timedelta(days=2),
                    price=nav, raw_verdict=0.5, target_allocation=0.5,
                    effective_voices=4, contributing_wallets=5,
                    nav=nav, hold_nav=nav,
                ),
            ])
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
