"""Plan 7 — the pinned mainnet facts must be mainnet-only and internally sound."""
from __future__ import annotations

from app.venues.lighter import mainnet_facts as mf


def test_endpoints_are_mainnet_never_testnet():
    assert mf.MAINNET_API_URL == "https://api.rh.lighter.xyz"
    assert mf.MAINNET_WS_URL == "wss://api.rh.lighter.xyz/stream"
    for url in (mf.MAINNET_API_URL, mf.MAINNET_WS_URL):
        assert "testnet" not in url.lower()
        assert "rh-testnet" not in url.lower()


def test_signing_domain_chain_id_is_verified_mainnet_value():
    assert mf.SIGNING_DOMAIN_CHAIN_ID == 466324
    assert mf.L1_DEPOSIT_CHAIN_ID == 4663


def test_collateral_is_usdg_not_usdc():
    # RH-mainnet collateral is USDG (asset 3); the SDK's ASSET_ID_USDC label is
    # wrong for this venue and must not leak into our facts.
    assert mf.COLLATERAL_ASSET_SYMBOL == "USDG"
    assert mf.COLLATERAL_ASSET_ID == 3
    assert mf.COLLATERAL_ASSET_DECIMALS == 6


def test_endpoint_paths_present_and_quirks_preserved():
    paths = mf.ENDPOINT_PATHS
    for key in ("order_books", "account", "accounts_by_l1_address", "apikeys",
                "recent_trades", "funding_rates", "deposit_networks"):
        assert key in paths, key
    # Funding is hyphenated (camelCase returns empty on this venue).
    assert paths["funding_rates"] == "/api/v1/funding-rates"
    # /info is not under /api/v1.
    assert paths["info"] == "/info"


def test_order_semantics_match_sdk():
    assert mf.ORDER_TYPES["LIMIT"] == 0 and mf.ORDER_TYPES["MARKET"] == 1
    assert mf.TIME_IN_FORCE["IMMEDIATE_OR_CANCEL"] == 0
    assert mf.TIME_IN_FORCE["POST_ONLY"] == 2
    assert mf.REDUCE_ONLY_SUPPORTED is True


def test_unresolved_facts_are_disclosed():
    # Honesty: the known gaps must be enumerated, not silently omitted.
    assert mf.UNRESOLVED_FACTS
    joined = " ".join(mf.UNRESOLVED_FACTS).lower()
    assert "deposit" in joined and "tx_type" in joined


def test_facts_snapshot_helper_flags_testnet_urls():
    facts = mf.MAINNET_FACTS
    assert facts.environment == "mainnet"
    assert facts.is_testnet_url("https://api.rh-testnet.lighter.xyz") is True
    assert facts.is_testnet_url(mf.MAINNET_API_URL) is False
