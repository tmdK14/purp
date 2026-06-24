"""Canonical base-asset normalization."""
from __future__ import annotations

import pytest

from app.services.asset_normalizer import canonical_base_asset


@pytest.mark.parametrize(
    "symbol,base,expected",
    [
        ("SOLUSDT", None, "SOL"),
        ("SOL-PERP", None, "SOL"),
        ("SOL-USD", None, "SOL"),
        ("SOL-USDT-SWAP", None, "SOL"),
        ("SOL/USDT", None, "SOL"),
        ("SOL/USD:USD", None, "SOL"),
        ("BTCUSDT", None, "BTC"),
        ("BTCUSD", None, "BTC"),
        ("1000PEPEUSDT", None, "1000PEPE"),
        ("ETH", None, "ETH"),
    ],
)
def test_parses_symbol_when_no_base(symbol, base, expected):
    assert canonical_base_asset(symbol, base) == expected


def test_prefers_existing_base_asset():
    # Trust the DB base over parsing the venue-specific symbol.
    assert canonical_base_asset("SOL-USDT-SWAP", "SOL") == "SOL"
    assert canonical_base_asset("kSHIBUSDT", "kSHIB") == "KSHIB"


def test_case_insensitive_and_trimmed():
    assert canonical_base_asset("solusdt", None) == "SOL"
    assert canonical_base_asset("  SOL-PERP  ", None) == "SOL"


def test_does_not_eat_whole_quote_only_ticker():
    # A market literally named "USD"/"USDT" must not normalize to empty.
    assert canonical_base_asset("USD", None) == "USD"
    assert canonical_base_asset("USDT", None) == "USDT"


def test_empty_input_is_safe():
    assert canonical_base_asset("", None) == ""
    assert canonical_base_asset("", "") == ""
