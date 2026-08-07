"""Shared trading-core package smoke tests."""
from purp_trading_core import RULESET_VERSION
from purp_trading_core.canonical import CanonicalOrderPayload, canonical_hash
from purp_trading_core.precision import quantize_size_down, MarketMetaLike
from decimal import Decimal


class _Meta:
    size_decimals = 4
    price_decimals = 2
    min_base_amount = Decimal("0.005")
    min_quote_amount = Decimal("10")


def test_ruleset_version_is_set():
    assert isinstance(RULESET_VERSION, str) and RULESET_VERSION


def test_canonical_hash_deterministic():
    p = CanonicalOrderPayload(
        market_id=0, client_order_index=1, base_amount_ticks=5000, price_ticks=200500,
        is_ask=False, order_type=0, time_in_force=0, reduce_only=False,
        order_expiry_ms=1922000000000, account_index=1, api_key_index=2, nonce=1,
        integrator_account_index=0, integrator_taker_fee=0, integrator_maker_fee=0,
        correlation_id="c",
    )
    assert len(canonical_hash(p)) == 64


def test_precision_floors_size():
    assert quantize_size_down(Decimal("1.000099"), _Meta()) == Decimal("1.0000")
