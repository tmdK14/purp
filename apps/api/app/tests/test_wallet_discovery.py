from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.jobs.wallet_discovery import (
    LIGHTER_SOURCE, SOURCE, lighter_account_candidate, rank_lighter_trade_accounts,
    select_leaderboard_candidates, stabilize_lighter_roster, sync_discovered_wallets,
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


def test_lighter_activity_rank_and_account_gates_include_market_zero():
    trades = [
        {
            "market_id": 0, "size": "10", "price": "2000",
            "ask_account_id": 101, "bid_account_id": 202,
        },
        {
            "market_id": 1, "size": "1", "price": "60000",
            "ask_account_id": 101, "bid_account_id": 2**48 - 1,
        },
    ]
    ranked = rank_lighter_trade_accounts(trades, 10)

    assert ranked[0]["address"] == "101"
    assert ranked[0]["market_count"] == 2
    assert all(row["address"] != str(2**48 - 1) for row in ranked)

    accepted = lighter_account_candidate(ranked[0], {
        "account_index": 101,
        "l1_address": "0x" + "a" * 40,
        "total_asset_value": "100000",
        "positions": [{"position": "2", "position_value": "50000"}],
    })
    rejected = lighter_account_candidate(ranked[0], {
        "account_index": 101,
        "total_asset_value": "100",
        "positions": [{"position": "2", "position_value": "50000"}],
    })

    assert accepted is not None and accepted["address"] == "101"
    assert rejected is None


def test_lighter_sync_is_venue_scoped_and_roster_keeps_forward_history():
    with Session(_engine()) as session:
        hyperliquid = TrackedWallet(
            venue_slug="hyperliquid", address="0x" + "1" * 40,
        )
        incumbents = [
            TrackedWallet(venue_slug="lighter", address=str(index), discovery_rank=index)
            for index in range(1, 5)
        ]
        session.add_all([hyperliquid, *incumbents])
        session.commit()

        selected = stabilize_lighter_roster(session, [
            {"address": str(index), "display_name": f"new-{index}", "score": 100 - index}
            for index in range(10, 14)
        ], limit=4)
        assert len({row["address"] for row in selected} & {"1", "2", "3", "4"}) == 3
        assert len({row["address"] for row in selected} & {"10", "11", "12", "13"}) == 1

        changes = sync_discovered_wallets(
            session, selected, venue_slug="lighter", source=LIGHTER_SOURCE,
        )

        assert changes["active"] == 4
        assert session.get(TrackedWallet, hyperliquid.id).is_active is True
        active_lighter = session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "lighter", TrackedWallet.is_active == True,  # noqa: E712
        )).all()
        assert len(active_lighter) == 4
        assert all(wallet.discovery_source == LIGHTER_SOURCE for wallet in active_lighter)
