from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx

from app.collectors.lighter import LighterAdapter


def _adapter(*, current_position: float = 0.0) -> LighterAdapter:
    details = {
        "order_book_details": [{
            "market_id": 1,
            "symbol": "BTC",
            "market_type": "perp",
            "status": "active",
            "last_trade_price": "110",
        }]
    }
    positions = [] if not current_position else [{
        "market_id": 1,
        "symbol": "BTC",
        "sign": 1 if current_position > 0 else -1,
        "position": str(abs(current_position)),
        "position_value": str(abs(current_position) * 110),
        "avg_entry_price": "100",
        "unrealized_pnl": "10",
        "liquidation_price": "50",
    }]
    account = {
        "code": 200,
        "accounts": [{
            "account_index": 101,
            "l1_address": "0x" + "a" * 40,
            "name": "",
            "total_asset_value": "100000",
            "cross_initial_margin_requirement": "1000",
            "available_balance": "90000",
            "positions": positions,
            "assets": [{"symbol": "USDC", "balance": "100000"}],
        }],
    }
    logs = [
        {
            "hash": "open",
            "time": "2026-07-20T00:00:01Z",
            "pubdata_type": "Trade",
            "pubdata": {"trade_pubdata": {
                "market_index": 1,
                "is_taker_ask": 0,
                "taker_account_index": "101",
                "maker_account_index": "202",
                "price": "100",
                "size": "1",
            }},
        },
        {
            "hash": "close",
            "time": "2026-07-20T00:00:02Z",
            "pubdata_type": "TradeWithFunding",
            "pubdata": {"trade_pubdata_with_funding": {
                "market_index": 1,
                "is_taker_ask": 1,
                "taker_account_index": "101",
                "maker_account_index": "202",
                "price": "110",
                "size": "1",
            }},
        },
        {
            "hash": "deposit",
            "time": "2026-07-20T00:00:03Z",
            "pubdata_type": "L1DepositV2",
            "pubdata": {"l1_deposit_pubdata_v2": {
                "account_index": "101",
                "asset_index": "USDC",
                "route_type": "PERPS",
                "accepted_amount": "2500",
            }},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "explorer.elliot.ai":
            return httpx.Response(200, json=logs)
        if "orderBookDetails" in request.url.path:
            return httpx.Response(200, json=details)
        if request.url.path.endswith("/account"):
            return httpx.Response(200, json=account)
        return httpx.Response(404, json={})

    return LighterAdapter(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_lighter_public_logs_become_position_consistent_forward_fills():
    adapter = _adapter(current_position=0.0)
    start_ms = int(datetime(2026, 7, 20, tzinfo=timezone.utc).timestamp() * 1000)

    state, flows, fills, complete = asyncio.run(
        adapter.fetch_wallet_activity("101", start_ms, {"BTC": 0.0})
    )

    assert complete is True
    assert state["address"] == "101"
    assert [row["side"] for row in fills] == ["buy", "sell"]
    assert [(row["start_position"], row["end_position"]) for row in fills] == [
        (0.0, 1.0), (1.0, 0.0),
    ]
    assert len(flows) == 1
    assert flows[0]["amount_usd"] == 2500.0


def test_lighter_truncated_or_inconsistent_coin_history_is_not_scored():
    adapter = _adapter(current_position=0.0)
    start_ms = int(datetime(2026, 7, 20, tzinfo=timezone.utc).timestamp() * 1000)

    _, _, fills, complete = asyncio.run(
        adapter.fetch_wallet_activity("101", start_ms, {"BTC": 2.0})
    )

    assert complete is True
    assert fills == []
