# Robinhood-Lighter MAINNET facts (Plan 7)

Venue: **Robinhood-branded Lighter mainnet**. All live values verified by
READ-ONLY GETs against `https://api.rh.lighter.xyz` and the vendored official
`lighter-sdk==1.1.2`. Retrieval timestamp for live endpoints: **2026-08-06
~18:53 UTC**. Environment: **mainnet**. No mutation, signing, deposit, or order
was performed. Do **not** reuse rh-testnet values.

Pinned in code: [`apps/api/app/venues/lighter/mainnet_facts.py`](../../apps/api/app/venues/lighter/mainnet_facts.py).

## Verified facts (HIGH confidence unless noted)

| Fact | Value | Source | Conf |
|---|---|---|---|
| API base URL | `https://api.rh.lighter.xyz` | SDK 1.1.2 `endpoint_profiles.py` ROBINHOOD; live 200 | HIGH |
| WebSocket URL | `wss://api.rh.lighter.xyz/stream` | SDK 1.1.2 `endpoint_profiles.py`; **live probe 2026-08-06** | HIGH (**VERIFIED**) |
| Signing-domain chain id | **466324** | `endpoint_profiles.py`; `signer_client.py` (`466324 if "api.rh.lighter" in url`) | HIGH |
| L1 deposit network | "Robinhood Mainnet" **chain_id 4663** | `/api/v1/deposit/networks` | HIGH |
| zk/L2 contract (`/info`) | `0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d` | live `/info` | MED (deployment chain + ABI not asserted) |
| Account lookup (by L1) | `GET /api/v1/accountsByL1Address?l1_address=` → `{sub_accounts:[...]}` | live 200 | HIGH |
| Account / index / positions / balance | `GET /api/v1/account?by=index\|l1_address&value=` → `{accounts:[{account_index,collateral,available_balance,positions:[...]}]}` | live 200 | HIGH |
| Market list | `GET /api/v1/orderBooks`; full: `GET /api/v1/orderBookDetails?market_id=` | live 200 | HIGH |
| Order book | `GET /api/v1/orderBookOrders?market_id=&limit=` | live 200 | HIGH |
| Trades | `GET /api/v1/recentTrades?market_id=&limit=`; `/api/v1/trades` | live 200 | HIGH |
| Funding rate | `GET /api/v1/funding-rates` (**hyphenated**; camelCase `fundingRates` is empty) | live 200 | HIGH |
| API-key listing | `GET /api/v1/apikeys?account_index=&api_key_index=` | live 200 | HIGH |
| ChangePubKey registration | Go `SignChangePubKey`; **EIP-191** L1 sig as `tx_info['L1Sig']`; submitted via `/api/v1/sendTx`; requires an existing account index | `signer_client.py` | HIGH (numeric tx_type in compiled binary) |
| Order types | LIMIT 0, MARKET 1, STOP_LOSS 2, STOP_LOSS_LIMIT 3, TAKE_PROFIT 4, TAKE_PROFIT_LIMIT 5, TWAP 6 | `signer_client.py` | HIGH |
| Time-in-force | IMMEDIATE_OR_CANCEL 0, GOOD_TILL_TIME 1, POST_ONLY 2 | `signer_client.py` | HIGH |
| Reduce-only | supported (`reduce_only` param / `ReduceOnly` struct field) | `signer_client.py` | HIGH |
| Min order sizes / precision | per-market `min_base_amount`, `min_quote_amount`, `supported_size_decimals`, `supported_price_decimals`, `supported_quote_decimals` (from `orderBooks`/`orderBookDetails`) | live | HIGH (varies per market; 65 markets) |
| Accepted collateral | **USDG** (asset_id **3**, 6 decimals). SDK's `ASSET_ID_USDC=3` is **mislabelled** for this venue | `orderBooks` quote asset; `assetDetails` | HIGH |
| Deposit flow | source network = Robinhood Mainnet (4663); `/info` gives only the L2 contract address | live | MED |
| Withdrawal | signed L2 tx `SignWithdraw(asset_index, route_type, amount)` → `/api/v1/sendTx` | `signer_client.py` | HIGH (not exercised) |
| Reconciliation | `/api/v1/accountActiveOrders`, `/accountInactiveOrders`, `/accountTxs`, `/nextNonce`, `/pnl`, `/positionFunding`, `/deposit/history` | SDK + live `nextNonce` | HIGH |
| Fee schedule | all markets currently `taker_fee`/`maker_fee` `0.0000` (`is_*_fee_enabled: true` → toggleable); perps `liquidation_fee 1.0000` | live | HIGH |
| Rate limits | no `X-RateLimit-*`/`Retry-After` headers surfaced (CloudFront-fronted) | live header dump | MED |

## WebSocket verification (VERIFIED — read-only, no auth)

Bounded read-only probe of `wss://api.rh.lighter.xyz/stream` on 2026-08-06:
- On connect → `{"type":"connected","session_id":…}`.
- Subscribe format → `{"type":"subscribe","channel":"<name>/<id|all>"}`:
  - `order_book/1` → channel `order_book:1` (asks/bids parsed OK)
  - `market_stats/all` → channel `market_stats:all` (index/mark/funding parsed OK)
- No authentication or signing required for public market-data channels; reconnect
  kept bounded in the adapter. Pinned in `mainnet_facts.WS_*`.

## Unresolved facts (honest gaps — never guessed)

1. Numeric L2 `tx_type` codes (CreateOrder/ChangePubKey/Withdraw) — compiled Go signer binary only. **UNRESOLVED.**
2. L1 deposit contract `deposit()` ABI / method signature — needs docs.lighter.xyz or on-chain ABI. **UNRESOLVED.**
3. Deployment chain of the `/info` contract vs the 4663 (L1 deposit) / 466324 (L2 signing) ids. **UNRESOLVED.**
4. Numeric API rate limits — undocumented in response headers. **UNRESOLVED.**
5. Owner mainnet `account_index` / `api_key_index` — resolved only in Phase 5 discovery. **UNRESOLVED.**

**Correctness trap:** any code reusing the SDK `ASSET_ID_USDC` name for mainnet
collateral is wrong — asset 3 is **USDG**.
