"""Verified Robinhood-Lighter MAINNET facts (Plan 7 — mainnet pivot).

Every value here was independently verified against the OFFICIAL sources on
2026-08-06 (see ``docs/mainnet/mainnet-facts.md`` for the full provenance table):

* the vendored official ``lighter-sdk==1.1.2`` ``endpoint_profiles.py`` (ROBINHOOD
  profile) and ``signer_client.py`` constants, and
* live READ-ONLY GETs against ``https://api.rh.lighter.xyz``.

This module holds URLs, a numeric signing-domain chain id, endpoint PATHS, and
market/collateral metadata only. It NEVER holds a credential, and it never
performs I/O. It is the single in-repo source of truth a production-readiness
check and the mainnet read-only adapter pin against, so nothing guesses a
mainnet endpoint or reuses a testnet value.

HARD RULE: no testnet fallback. The venue is the RH-Lighter mainnet
(``api.rh.lighter.xyz``); the rh-testnet host (``api.rh-testnet.lighter.xyz``)
must never appear here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .endpoint_profile import ROBINHOOD_MAINNET

#: Verified live 2026-08-06 (~18:53 UTC) against api.rh.lighter.xyz + SDK 1.1.2.
FACTS_RETRIEVED_AT = "2026-08-06T18:53:00Z"
ENVIRONMENT = "mainnet"

# --- Endpoints (verbatim from official SDK 1.1.2 ROBINHOOD profile) ----------
MAINNET_API_URL = ROBINHOOD_MAINNET.api_url          # https://api.rh.lighter.xyz
MAINNET_WS_URL = ROBINHOOD_MAINNET.ws_url            # wss://api.rh.lighter.xyz/stream
SIGNING_DOMAIN_CHAIN_ID = ROBINHOOD_MAINNET.chain_id  # 466324 (L2 signing domain)

# --- Chain topology (verified via /info + /api/v1/deposit/networks) ----------
#: L1 deposit network reported by /api/v1/deposit/networks ("Robinhood Mainnet").
L1_DEPOSIT_CHAIN_ID = 4663
#: The zkLighter L2 contract address reported by /info. NOTE: its L1 deployment
#: chain and its deposit() ABI are NOT asserted by the API and remain UNRESOLVED
#: (docs/on-chain ABI required) — see mainnet-facts.md. Pinned for reconciliation
#: identity only; no deposit is constructed in Phase 1.
INFO_CONTRACT_ADDRESS = "0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d"

# --- Collateral --------------------------------------------------------------
#: RH-mainnet collateral asset is USDG (asset_id 3), 6 decimals. The official
#: SDK constant ``ASSET_ID_USDC=3`` is MISLABELLED for this venue — asset 3 is
#: USDG, not USDC. Do not reuse the USDC naming for mainnet collateral.
COLLATERAL_ASSET_SYMBOL = "USDG"
COLLATERAL_ASSET_ID = 3
COLLATERAL_ASSET_DECIMALS = 6

# --- REST endpoint paths (relative to {base}/api/v1 unless noted) ------------
# Exact paths verified live; note the non-uniform casing quirks that the adapter
# must respect (funding is hyphenated; positions/balances come from `account`).
ENDPOINT_PATHS: dict[str, str] = {
    "info": "/info",                                   # NOT under /api/v1
    "order_books": "/api/v1/orderBooks",
    "order_book_details": "/api/v1/orderBookDetails",  # ?market_id=
    "order_book_orders": "/api/v1/orderBookOrders",    # ?market_id=&limit=
    "recent_trades": "/api/v1/recentTrades",           # ?market_id=&limit=
    "trades": "/api/v1/trades",
    "funding_rates": "/api/v1/funding-rates",          # HYPHENATED; camelCase is empty
    "exchange_stats": "/api/v1/exchangeStats",
    "account": "/api/v1/account",                      # ?by=index|l1_address&value=
    "accounts_by_l1_address": "/api/v1/accountsByL1Address",  # ?l1_address=
    "apikeys": "/api/v1/apikeys",                      # ?account_index=&api_key_index=
    "next_nonce": "/api/v1/nextNonce",
    "active_orders": "/api/v1/accountActiveOrders",
    "inactive_orders": "/api/v1/accountInactiveOrders",
    "account_txs": "/api/v1/accountTxs",
    "position_funding": "/api/v1/positionFunding",
    "pnl": "/api/v1/pnl",
    "deposit_networks": "/api/v1/deposit/networks",
    "deposit_history": "/api/v1/deposit/history",
}

# --- Order semantics (verbatim from SDK 1.1.2 signer_client.py) --------------
# --- WebSocket (VERIFIED live 2026-08-06, read-only, no auth) ----------------
# Bounded read-only probe of wss://api.rh.lighter.xyz/stream succeeded:
#   on connect -> {"type":"connected","session_id":...}
#   subscribe  -> {"type":"subscribe","channel":"<name>/<id|all>"}
#     e.g. "order_book/1"      -> channel "order_book:1"  (asks/bids)
#          "market_stats/all"  -> channel "market_stats:all" (index/mark/funding)
# No authentication or signing is required for public market-data channels.
WS_VERIFIED = True
WS_CONNECT_EVENT_TYPE = "connected"
WS_SUBSCRIBE_FORMAT = '{"type":"subscribe","channel":"<name>/<id|all>"}'
WS_PUBLIC_CHANNELS = ("order_book/<market_id>", "market_stats/all")

ORDER_TYPES: dict[str, int] = {
    "LIMIT": 0, "MARKET": 1, "STOP_LOSS": 2, "STOP_LOSS_LIMIT": 3,
    "TAKE_PROFIT": 4, "TAKE_PROFIT_LIMIT": 5, "TWAP": 6,
}
TIME_IN_FORCE: dict[str, int] = {
    "IMMEDIATE_OR_CANCEL": 0, "GOOD_TILL_TIME": 1, "POST_ONLY": 2,
}
REDUCE_ONLY_SUPPORTED = True

# --- Facts that remain UNRESOLVED (honest gaps; never guessed) ---------------
UNRESOLVED_FACTS: tuple[str, ...] = (
    "numeric L2 tx_type codes (compiled Go signer binary only)",
    "L1 deposit contract deposit() ABI / method signature (docs/on-chain needed)",
    "relationship of INFO_CONTRACT_ADDRESS deployment chain vs 4663/466324",
    "numeric API rate limits (no X-RateLimit-* headers surfaced)",
    "mainnet account_index / api_key_index for the owner (Phase 5 discovery)",
)


@dataclass(frozen=True, slots=True)
class MainnetFacts:
    """Immutable snapshot of the verified mainnet facts, for injection/labelling."""

    environment: str = ENVIRONMENT
    api_url: str = MAINNET_API_URL
    ws_url: str = MAINNET_WS_URL
    signing_domain_chain_id: int = SIGNING_DOMAIN_CHAIN_ID
    l1_deposit_chain_id: int = L1_DEPOSIT_CHAIN_ID
    collateral_symbol: str = COLLATERAL_ASSET_SYMBOL
    collateral_decimals: int = COLLATERAL_ASSET_DECIMALS
    retrieved_at: str = FACTS_RETRIEVED_AT
    unresolved: tuple[str, ...] = field(default=UNRESOLVED_FACTS)

    def is_testnet_url(self, url: str) -> bool:
        low = (url or "").lower()
        return "testnet" in low or "rh-testnet" in low


MAINNET_FACTS = MainnetFacts()

__all__ = [
    "MAINNET_FACTS", "MainnetFacts", "MAINNET_API_URL", "MAINNET_WS_URL",
    "SIGNING_DOMAIN_CHAIN_ID", "L1_DEPOSIT_CHAIN_ID", "INFO_CONTRACT_ADDRESS",
    "COLLATERAL_ASSET_SYMBOL", "COLLATERAL_ASSET_ID", "COLLATERAL_ASSET_DECIMALS",
    "ENDPOINT_PATHS", "ORDER_TYPES", "TIME_IN_FORCE", "REDUCE_ONLY_SUPPORTED",
    "UNRESOLVED_FACTS", "FACTS_RETRIEVED_AT", "ENVIRONMENT",
]
