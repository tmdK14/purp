"""Typed, precision-safe DTOs parsed from the pinned Lighter fixtures."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.venues.lighter.types import (
    MalformedMarketMeta,
    MalformedVenuePayload,
    MarketMeta,
    VenueBalance,
    VenueFill,
    VenueOrderView,
    VenuePosition,
    by_market_id,
    parse_order_book_details,
)

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "lighter"


def _load(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


def test_from_order_book_detail_parses_btc():
    payload = _load("order_book_details.json")
    btc = next(
        e for e in payload["order_book_details"] if e["symbol"] == "BTC"
    )
    meta = MarketMeta.from_order_book_detail(btc)
    assert meta.market_id == 1
    assert meta.symbol == "BTC"
    assert meta.status == "active"
    assert meta.size_decimals == 5
    assert meta.price_decimals == 1
    assert meta.min_base_amount == Decimal("0.00020")
    assert meta.min_quote_amount == Decimal("10.000000")
    assert meta.taker_fee == Decimal("0.0000")
    assert meta.maker_fee == Decimal("0.0000")
    assert isinstance(meta.min_base_amount, Decimal)


def test_from_order_book_detail_parses_eth():
    payload = _load("order_book_details.json")
    eth = next(
        e for e in payload["order_book_details"] if e["symbol"] == "ETH"
    )
    meta = MarketMeta.from_order_book_detail(eth)
    assert meta.market_id == 0
    assert meta.size_decimals == 4
    assert meta.price_decimals == 2
    assert meta.min_base_amount == Decimal("0.0050")


def test_parse_order_book_details_keyed_by_symbol():
    metas = parse_order_book_details(_load("order_book_details.json"))
    assert set(metas) == {"BTC", "ETH", "SOL"}
    assert metas["BTC"].market_id == 1
    assert metas["ETH"].size_decimals == 4


def test_by_market_id_keyed_by_market_id():
    metas = by_market_id(_load("order_book_details.json"))
    assert set(metas) == {0, 1, 2}
    assert metas[1].symbol == "BTC"
    assert metas[0].symbol == "ETH"


def test_malformed_market_meta_missing_key_raises():
    with pytest.raises(MalformedMarketMeta):
        MarketMeta.from_order_book_detail(
            {"symbol": "BTC", "market_id": 1, "status": "active"}
        )


def test_market_meta_rejects_float_field():
    with pytest.raises(TypeError):
        MarketMeta(
            market_id=1,
            symbol="BTC",
            status="active",
            size_decimals=5,
            price_decimals=1,
            min_base_amount=0.0002,  # float
            min_quote_amount=Decimal("10"),
            taker_fee=Decimal("0"),
            maker_fee=Decimal("0"),
        )


def test_market_meta_rejects_empty_symbol():
    with pytest.raises(ValueError):
        MarketMeta(
            market_id=1,
            symbol="",
            status="active",
            size_decimals=5,
            price_decimals=1,
            min_base_amount=Decimal("0.0002"),
            min_quote_amount=Decimal("10"),
            taker_fee=Decimal("0"),
            maker_fee=Decimal("0"),
        )


def test_venue_order_view_from_wire_and_filled():
    orders = _load("account_inactive_orders.json")["orders"]
    # Amounts arrive as decimal strings; scaling uses the market's decimals.
    filled = VenueOrderView.from_wire(orders[0], price_decimals=2, size_decimals=4)
    assert filled.order_index == 500002
    assert filled.client_order_index == 100002
    assert filled.is_ask is False
    assert filled.price_ticks == 200500
    assert filled.initial_base_ticks == 5000
    assert filled.remaining_base_ticks == 0
    assert filled.filled_base_ticks == 5000
    assert filled.status == "filled"

    partial = VenueOrderView.from_wire(orders[1], price_decimals=2, size_decimals=4)
    assert partial.remaining_base_ticks == 2000
    assert partial.filled_base_ticks == 3000

    reduce_only = VenueOrderView.from_wire(orders[2], price_decimals=2, size_decimals=4)
    assert reduce_only.is_ask is True
    assert reduce_only.reduce_only is True
    assert reduce_only.filled_base_ticks == 0


def test_venue_order_view_rejects_float():
    with pytest.raises(TypeError):
        VenueOrderView(
            order_index=1,
            client_order_index=1,
            market_id=0,
            is_ask=False,
            price_ticks=1.0,  # float
            initial_base_ticks=10,
            remaining_base_ticks=5,
            order_type="limit",
            time_in_force="immediate-or-cancel",
            reduce_only=False,
            status=2,
            expiry_ms=0,
        )


def test_venue_order_view_rejects_negative_ticks():
    with pytest.raises(ValueError):
        VenueOrderView(
            order_index=1,
            client_order_index=1,
            market_id=0,
            is_ask=False,
            price_ticks=-1,
            initial_base_ticks=10,
            remaining_base_ticks=5,
            order_type="limit",
            time_in_force="immediate-or-cancel",
            reduce_only=False,
            status="filled",
            expiry_ms=0,
        )


def test_venue_fill_from_wire():
    """A trade is two-sided: our side is chosen by matching account_index."""
    trades = _load("trades.json")["trades"]
    fill = VenueFill.from_wire(
        trades[0], account_index=900001, price_decimals=2, size_decimals=4
    )
    assert fill.trade_id == 700001
    assert fill.order_index == 500003          # ask_id, because we are the ask
    assert fill.client_order_index == 100003   # ask_client_id
    assert fill.market_id == 0
    assert fill.is_ask is True
    assert fill.price_ticks == 200450          # "2004.50" scaled by 2 decimals
    assert fill.size_ticks == 200              # "0.0200" scaled by 4 decimals
    # Both venue fees are zero, so recording 0 is accurate, not an assumption.
    assert fill.taker_fee == 0 and fill.maker_fee == 0
    assert fill.timestamp_ms == 1784301100000


def test_venue_fill_rejects_a_trade_from_another_account():
    trades = _load("trades.json")["trades"]
    with pytest.raises(MalformedVenuePayload):
        VenueFill.from_wire(
            trades[0], account_index=424242, price_decimals=2, size_decimals=4
        )


def test_venue_fill_rejects_float():
    with pytest.raises(TypeError):
        VenueFill(
            trade_id=1,
            order_index=1,
            client_order_index=1,
            market_id=0,
            is_ask=False,
            price_ticks=1.0,  # float
            size_ticks=1,
            taker_fee=0,
            maker_fee=0,
            timestamp_ms=0,
        )


def test_venue_position_from_wire_and_signed_size():
    account = _load("account_snapshot.json")["accounts"][0]
    pos = VenuePosition.from_wire(account["positions"][0])
    assert pos.market_id == 0
    assert pos.symbol == "ETH"
    assert pos.sign == 1
    assert pos.base_size == Decimal("0.5000")
    assert pos.signed_size == Decimal("0.5000")
    assert pos.avg_entry_price == Decimal("2000.00")
    assert pos.liquidation_price == Decimal("1450.00")


def test_venue_position_short_signed_size():
    pos = VenuePosition(
        market_id=0,
        symbol="ETH",
        sign=-1,
        base_size=Decimal("0.5000"),
        avg_entry_price=Decimal("2000.00"),
        position_value=Decimal("1000.00"),
        unrealized_pnl=Decimal("0"),
        liquidation_price=None,
    )
    assert pos.signed_size == Decimal("-0.5000")


def test_venue_position_flat_signed_size():
    pos = VenuePosition(
        market_id=0,
        symbol="ETH",
        sign=0,
        base_size=Decimal("0"),
        avg_entry_price=Decimal("0"),
        position_value=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        liquidation_price=None,
    )
    assert pos.signed_size == Decimal("0")


def test_venue_position_rejects_float():
    with pytest.raises(TypeError):
        VenuePosition(
            market_id=0,
            symbol="ETH",
            sign=1,
            base_size=0.5,  # float
            avg_entry_price=Decimal("2000"),
            position_value=Decimal("1000"),
            unrealized_pnl=Decimal("0"),
            liquidation_price=None,
        )


def test_venue_balance_from_wire():
    account = _load("account_snapshot.json")["accounts"][0]
    bal = VenueBalance.from_wire(account)
    assert bal.account_index == 900001
    assert bal.collateral == Decimal("1025.400000")
    assert bal.available_balance == Decimal("812.150000")
    assert bal.total_asset_value == Decimal("1031.900000")


def test_venue_balance_rejects_float():
    with pytest.raises(TypeError):
        VenueBalance(
            account_index=1,
            collateral=1025.4,  # float
            available_balance=Decimal("812"),
            total_asset_value=Decimal("1031"),
        )


def test_malformed_venue_payload_missing_key_raises():
    with pytest.raises(MalformedVenuePayload):
        VenueFill.from_wire(
            {"trade_id": 1}, account_index=900001, price_decimals=2, size_decimals=4
        )
