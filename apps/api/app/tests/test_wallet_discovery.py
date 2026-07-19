from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.jobs.wallet_discovery import (
    SOURCE, select_leaderboard_candidates, sync_discovered_wallets,
)
from app.models import TrackedWallet, WalletCohort, WalletCohortMember


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _leaderboard_row(
    address: str, *, equity=1_000_000, all_pnl=2_000_000,
    month_pnl=100_000, week_pnl=25_000, month_volume=20_000_000,
):
    return {
        "ethAddress": address,
        "accountValue": str(equity),
        "windowPerformances": [
            ["day", {"pnl": "1000", "roi": "0.001", "vlm": "100000"}],
            ["week", {"pnl": str(week_pnl), "roi": "0.02", "vlm": "1000000"}],
            ["month", {"pnl": str(month_pnl), "roi": "0.1", "vlm": str(month_volume)}],
            ["allTime", {"pnl": str(all_pnl), "roi": "1.0", "vlm": "100000000"}],
        ],
    }


def test_leaderboard_selection_is_ranked_and_gated():
    strongest = _leaderboard_row("0x" + "1" * 40, all_pnl=10_000_000)
    good = _leaderboard_row("0x" + "2" * 40)
    too_small = _leaderboard_row("0x" + "3" * 40, equity=10_000)
    losing = _leaderboard_row(
        "0x" + "4" * 40, month_pnl=-10, week_pnl=-10,
    )

    selected = select_leaderboard_candidates(
        [good, too_small, losing, strongest], limit=10,
    )

    assert [row["address"] for row in selected] == [
        strongest["ethAddress"], good["ethAddress"],
    ]


def test_roster_sync_activates_selected_and_retires_without_deleting_history():
    with Session(_engine()) as session:
        retained = TrackedWallet(
            venue_slug="hyperliquid", address="0x" + "1" * 40,
        )
        retired = TrackedWallet(
            venue_slug="hyperliquid", address="0x" + "2" * 40,
        )
        cohort = WalletCohort(slug="top", name="Top")
        session.add_all([retained, retired, cohort])
        session.commit()
        session.refresh(retained)
        session.refresh(retired)
        session.refresh(cohort)
        member = WalletCohortMember(cohort_id=cohort.id, wallet_id=retired.id)
        session.add(member)
        session.commit()
        session.refresh(member)

        changes = sync_discovered_wallets(session, [
            {"address": retained.address, "display_name": "Retained"},
            {"address": "0x" + "3" * 40, "display_name": "New"},
        ])

        wallets = {
            wallet.address: wallet for wallet in session.exec(select(TrackedWallet)).all()
        }
        assert changes == {"active": 2, "created": 1, "reactivated": 0, "retired": 1}
        assert wallets[retained.address].is_active is True
        assert wallets[retained.address].discovery_source == SOURCE
        assert wallets[retained.address].discovery_rank == 1
        assert wallets[retired.address].is_active is False
        assert wallets["0x" + "3" * 40].is_active is True
        assert session.get(WalletCohortMember, member.id).enabled is False
