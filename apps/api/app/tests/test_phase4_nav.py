"""The single deterministic NAV path and its snapshot triggers.

NAV calculation version 1:

    nav_pre_fee = cash + open-position unrealized PnL + funding receivables
                  - funding liabilities - accrued trading fees (0 in v1)
    accrued_performance_fees = q_down(max(0, pre_fee_price - hwm)
                                      * total_shares * fee_bps / 10000)
    net_asset_value = nav_pre_fee - accrued_performance_fees

A stale or missing mark makes the whole calculation *unavailable*; nothing may
substitute zero for a position that cannot be priced.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from itertools import count

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.services import queries
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import NavSnapshot, Position, Vault
from app.v1.money import mul, q
from app.v1.vaults import nav


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def market_row(market="BTC-PERP", *, price="100", bid=None, ask=None,
               volume="10000000", stale=False) -> dict:
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "paper",
        "price": Decimal(price),
        "age_seconds": None if stale else 0.0,
        "stale": stale,
        "timestamp": NOW,
        "orderbook_timestamp": NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(bid) if bid else Decimal(price) - Decimal("0.5"),
        "best_ask": Decimal(ask) if ask else Decimal(price) + Decimal("0.5"),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal(volume),
        "funding_rate": Decimal("0.0001"),
    }


def install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


def make_vault(session, *, cash="1100", shares="1000", fee_bps=2000, hwm="1") -> Vault:
    row = Vault(
        agent_id=next(_counter), name="nav-vault", mode="paper", status="active",
        cash_balance=q(Decimal(cash)), total_shares=q(Decimal(shares)),
        performance_fee_bps=fee_bps, high_water_mark=q(Decimal(hwm)),
        share_price=q(Decimal("1")),
    )
    session.add(row)
    session.flush()
    return row


def make_position(session, vault, *, market="BTC-PERP", side="long", quantity="10",
                  entry="100", funding="0", status="open", realized="0") -> Position:
    row = Position(
        vault_id=vault.id, agent_id=vault.agent_id, market=market, side=side,
        quantity=q(Decimal(quantity)) if status == "open" else q(Decimal(0)),
        entry_price=q(Decimal(entry)), mark_price=q(Decimal(entry)),
        notional=q(mul(Decimal(quantity), Decimal(entry))) if status == "open" else q(Decimal(0)),
        status=status, funding_paid=q(Decimal(funding)),
        realized_pnl=q(Decimal(realized)),
    )
    session.add(row)
    session.flush()
    return row


# --- the formula -----------------------------------------------------------


def test_nav_formula_hand_computed(session, monkeypatch):
    install_market(monkeypatch, market_row(price="102"))
    vault = make_vault(session)
    make_position(session, vault, funding="-3")

    result = nav.compute_nav(session, vault, now=NOW)

    assert result.available is True
    assert result.cash == Decimal("1100")
    assert result.position_value == Decimal("20")          # 10 x (102 - 100)
    assert result.receivables == Decimal("0")
    assert result.liabilities == Decimal("3")
    assert result.accrued_trading_fees == Decimal("0")
    assert result.accrued_funding == Decimal("-3")
    assert result.nav_pre_fee == Decimal("1117")
    # pre-fee price 1.117; eligible 0.117/share; fee 0.117 x 1000 x 20% = 23.4
    assert result.accrued_performance_fees == Decimal("23.4")
    assert result.net_asset_value == Decimal("1093.6")
    assert result.share_price == Decimal("1.0936")
    assert result.gross_exposure == Decimal("1020")        # 10 x 102
    assert result.missing_markets == ()
    assert result.reconciliation["calculation_version"] == 1


def test_positive_funding_is_a_receivable(session, monkeypatch):
    install_market(monkeypatch, market_row(price="100"))
    vault = make_vault(session, cash="1000", shares="1000", fee_bps=0)
    make_position(session, vault, funding="7")

    result = nav.compute_nav(session, vault, now=NOW)
    assert result.receivables == Decimal("7")
    assert result.liabilities == Decimal("0")
    assert result.net_asset_value == Decimal("1007")


def test_no_fee_accrues_at_or_below_the_high_water_mark(session, monkeypatch):
    install_market(monkeypatch, market_row(price="90"))
    vault = make_vault(session, cash="1000", shares="1000", hwm="1")
    make_position(session, vault)  # unrealized 10 x (90-100) = -100

    result = nav.compute_nav(session, vault, now=NOW)
    assert result.nav_pre_fee == Decimal("900")
    assert result.accrued_performance_fees == Decimal("0")
    assert result.net_asset_value == Decimal("900")


def test_closed_positions_contribute_funding_but_no_value(session, monkeypatch):
    install_market(monkeypatch, market_row(price="100"))
    vault = make_vault(session, cash="1000", shares="1000", fee_bps=0)
    make_position(session, vault, status="closed", funding="-2")

    result = nav.compute_nav(session, vault, now=NOW)
    assert result.position_value == Decimal("0")
    assert result.accrued_funding == Decimal("-2")
    assert result.net_asset_value == Decimal("998")


def test_empty_vault_nav_is_cash_and_price_is_one(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_vault(session, cash="0", shares="0", fee_bps=0)
    result = nav.compute_nav(session, vault, now=NOW)
    assert result.available is True
    assert result.net_asset_value == Decimal("0")
    assert result.share_price == Decimal("1")


# --- unavailability --------------------------------------------------------


def test_stale_mark_makes_nav_unavailable(session, monkeypatch):
    install_market(monkeypatch, market_row(stale=True))
    vault = make_vault(session)
    make_position(session, vault)

    result = nav.compute_nav(session, vault, now=NOW)
    assert result.available is False
    assert result.missing_markets == ("BTC-PERP",)
    with pytest.raises(V1Error) as caught:
        nav.require_available(result)
    assert caught.value.code == ErrorCode.NAV_UNAVAILABLE


def test_absent_market_makes_nav_unavailable(session, monkeypatch):
    install_market(monkeypatch)  # empty cache
    vault = make_vault(session)
    make_position(session, vault, market="ETH-PERP")

    result = nav.compute_nav(session, vault, now=NOW)
    assert result.available is False
    assert result.missing_markets == ("ETH-PERP",)


def test_unavailable_snapshot_is_recorded_and_never_prices_the_vault(session, monkeypatch):
    install_market(monkeypatch, market_row(stale=True))
    vault = make_vault(session)
    make_position(session, vault)
    before_price = q(vault.share_price)
    before_nav = q(vault.net_asset_value)

    row = nav.record_snapshot(session, vault, now=NOW, trigger="interval",
                              period_key="interval:1")
    session.flush()

    assert row.status == "unavailable"
    assert row.reconciliation["missing_markets"] == ["BTC-PERP"]
    assert q(vault.share_price) == before_price
    assert q(vault.net_asset_value) == before_nav


# --- snapshots -------------------------------------------------------------


def test_snapshot_records_components_and_updates_the_vault_cache(session, monkeypatch):
    install_market(monkeypatch, market_row(price="102"))
    vault = make_vault(session)
    make_position(session, vault, funding="-3")

    row = nav.record_snapshot(session, vault, now=NOW, trigger="deposit")
    session.flush()

    assert row.status == "complete"
    assert row.trigger == "deposit"
    assert row.calculation_version == 1
    assert q(row.net_assets) == Decimal("1093.6")
    assert q(row.share_price) == Decimal("1.0936")
    assert q(row.accrued_performance_fees) == Decimal("23.4")
    assert q(row.gross_exposure) == Decimal("1020")
    # Components re-add to the recorded NAV.
    total = (
        q(row.cash_balance) + q(row.position_value) + q(row.receivables)
        - q(row.liabilities) - q(row.accrued_trading_fees)
        - q(row.accrued_performance_fees)
    )
    assert total == q(row.net_assets)
    assert q(vault.net_asset_value) == Decimal("1093.6")
    assert q(vault.share_price) == Decimal("1.0936")


def test_duplicate_period_key_returns_the_first_row(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_vault(session, cash="1000", shares="0", fee_bps=0)

    first = nav.record_snapshot(session, vault, now=NOW, trigger="day_boundary",
                                period_key="day:2026-07-24")
    session.flush()
    second = nav.record_snapshot(session, vault, now=NOW, trigger="day_boundary",
                                 period_key="day:2026-07-24")
    session.flush()

    assert second.id == first.id
    rows = session.exec(select(NavSnapshot)).all()
    assert len(rows) == 1


# --- trigger wiring --------------------------------------------------------


def test_adapter_fill_writes_a_fill_snapshot(session, monkeypatch):
    from app.tests.test_phase3_execution_adapter import (
        book as adapter_book,
        request as adapter_request,
        vault as adapter_vault,
    )
    from app.v1.execution.interface import adapter_for

    install_market(monkeypatch, market_row())
    subject = adapter_vault(session, mode="paper")
    adapter = adapter_for(session, subject)
    adapter.submit_order(adapter_request(session, subject, quote=adapter_book()))

    rows = session.exec(
        select(NavSnapshot).where(NavSnapshot.vault_id == subject.id)
    ).all()
    assert [row.trigger for row in rows] == ["fill"]


def test_closing_fill_writes_a_position_close_snapshot(session, monkeypatch):
    from app.tests.test_phase3_execution_adapter import (
        book as adapter_book,
        request as adapter_request,
        seed_position,
        vault as adapter_vault,
    )
    from app.v1.execution.interface import adapter_for

    install_market(monkeypatch, market_row())
    subject = adapter_vault(session, mode="paper")
    seed_position(session, subject, quantity="5", entry="100")
    adapter = adapter_for(session, subject)
    # A close intent names the *position's* side; the fill direction is derived.
    adapter.submit_order(
        adapter_request(
            session, subject, quantity="5", quote=adapter_book(),
            action="close", side="long",
        )
    )

    rows = session.exec(
        select(NavSnapshot).where(NavSnapshot.vault_id == subject.id)
    ).all()
    assert [row.trigger for row in rows] == ["position_close"]


def test_shadow_settlement_writes_no_snapshot(session, monkeypatch):
    from app.tests.test_phase3_execution_adapter import (
        book as adapter_book,
        request as adapter_request,
        vault as adapter_vault,
    )
    from app.v1.execution.interface import adapter_for

    install_market(monkeypatch, market_row())
    subject = adapter_vault(session, mode="shadow")
    adapter = adapter_for(session, subject)
    adapter.submit_order(
        adapter_request(session, subject, quote=adapter_book(), venue="binance")
    )

    rows = session.exec(select(NavSnapshot)).all()
    assert rows == []


def test_funding_accrual_writes_a_funding_snapshot(session, monkeypatch):
    from app.jobs import paper_engine
    from app.tests.test_phase3_jobs import seed_position as jobs_seed_position

    install_market(monkeypatch, market_row())
    vault = make_vault(session, cash="100000", shares="0", fee_bps=0)
    jobs_seed_position(session, vault)

    accrued = paper_engine.accrue_funding(session, now=NOW)
    assert accrued == 1

    rows = session.exec(
        select(NavSnapshot).where(NavSnapshot.vault_id == vault.id)
    ).all()
    assert [row.trigger for row in rows] == ["funding"]
