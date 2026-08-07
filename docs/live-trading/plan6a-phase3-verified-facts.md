# Plan 6A — Phase 2 & 3 authoritative fact verification (live testnet)

Recorded from **live** probes of the official Robinhood Chain testnet RPC and the
Lighter testnet REST API on branch `live-trading/plan-6a`. Every row lists the
value, the authoritative source, the exact verification command, the observed
result, and a confidence level. No credentials, private keys, or secrets are used
or recorded here. Testnet assets have no monetary value; mainnet is excluded.

Verification date: 2026-08-04 (UTC).

## Phase 2 — Robinhood Chain testnet (EVM L1)

| Fact | Value | Source | Verification command | Observed | Confidence |
|---|---|---|---|---|---|
| Testnet chain ID | `46630` (`0xb626`) | Official RH Chain config | `curl -s -X POST https://rpc.testnet.chain.robinhood.com -H 'content-type: application/json' --data '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}'` | `{"jsonrpc":"2.0","id":1,"result":"0xb626"}` → 46630 | **High (verified live)** |
| Public testnet RPC | `https://rpc.testnet.chain.robinhood.com` | Official | (above) | Reachable, correct chainId | **High** |
| Testnet explorer | `https://explorer.testnet.chain.robinhood.com` | Official | n/a | — | High (documented) |

**Namespace caution (unchanged):** the Robinhood **EVM** chain id `46630` is NOT
the Lighter **signing-domain** id. Do not derive Lighter signing facts from 46630.

## Phase 3 — Lighter testnet venue (REST API)

Base URL confirmed live: **`https://api.rh-testnet.lighter.xyz`**; all endpoints
are under `/api/v1/`. Lighter returns a numeric `code` (200 = success) inside a
200 HTTP body.

| Fact | Value | Verification command (`B=https://api.rh-testnet.lighter.xyz/api/v1`) | Observed | Confidence |
|---|---|---|---|---|
| Testnet API base URL | `https://api.rh-testnet.lighter.xyz/api/v1` | `curl -s "$B/orderBookDetails"` | `code:200` + market list | **High (verified live)** |
| Market: **ETH** | `market_id=0`, `size_decimals=4`, `price_decimals=2`, `min_base_amount=0.0050`, `min_quote_amount=10.000000`, `quote_decimals=6` | `curl -s "$B/orderBookDetails"` | present, `status:active`, `mark_price≈1869.39` | **High** |
| Market: **SOL** | `market_id=2`, `size_decimals=3`, `price_decimals=3`, `min_base_amount=0.050`, `min_quote_amount=10.000000` | (same) | present, `status:active` | **High** |
| Margin fractions (ETH) | `default_initial_margin_fraction=500`, `min=200`, `maintenance=120`, `closeout=80` (basis points-style) | (same) | present | **High** |
| Nonce endpoint | `GET /nextNonce?account_index={a}&api_key_index={k}` → `{"code":200,"nonce":N}` | `curl -s "$B/nextNonce?account_index=0&api_key_index=0"` | `{"code":200,"nonce":0}` | **High** — params are `account_index` + `api_key_index` (NOT `by/value`; that returns `code:20001 invalid param`) |
| Account read | `GET /account?by=index&value={index}` → `{"code":200,"accounts":[{...collateral,positions,assets}]}` (public on testnet) | `curl -s "$B/account?by=index&value=0"` | `code:200`, one account, `collateral`, `positions:[]`, `assets:[...]` | **High** — matches `read_gateway.get_account_snapshot` |
| Account-index discovery | `GET /accountsByL1Address?l1_address={0x..}` → `{"code":200,"sub_accounts":[...]}` | `curl -s "$B/accountsByL1Address?l1_address=0x00..00"` | `code:200`, `sub_accounts[]` | **High** — Phase-5 discovery path |
| API-key lookup | `GET /apikeys?account_index={a}&api_key_index={k}` (returns registered pubkey; `code:21109 "api key not found"` if unregistered) | `curl -s "$B/apikeys?account_index=0&api_key_index=0"` | `{"code":21109,"message":"api key not found"}` | **High** — Phase-5 verification endpoint exists |
| Order book (live) | `GET /orderBookOrders?market_id={m}&limit={n}` → bids/asks | `curl -s "$B/orderBookOrders?market_id=0&limit=1"` | ETH resting **bid @ 1500.00** (owner acct 3), asks empty | **High** — enables a limit order placed away from market for the KAT |
| System config | `GET /systemConfig` → pool indices + integrator fee caps | `curl -s "$B/systemConfig"` | `code:200`, pool/fee config (no collateral-token/deposit addresses) | **High** |
| Order books list | `GET /orderBooks` | `curl ... -o /dev/null -w "%{http_code}"` | `200` | High |

### Endpoints probed that are NOT exposed (returned 404)
`status`, `info`, `blockchainConfig`, `bridgeConfig`, `assets`, `deposit`,
`depositHistory`, `apiKeys` (note the working one is lowercase `apikeys`),
`layer2BasicInfo`. Collateral-token address, decimals, deposit contract, and
allowance spender are **not** discoverable from these public REST endpoints and
must come from official Lighter docs / SDK / deployed-contract evidence.

## Official Lighter SDK endpoint-profile evidence (signing-domain VERIFIED)

Source: the official `lighter-sdk` PyPI package, module `lighter/endpoint_profiles.py`.
The `1.1.1` currently pinned does **not** contain endpoint profiles and its
`signer_client.py` derives `chain_id = 304 if ("mainnet" in url or "api" in url)
else 300` — which mis-selects **304** for `api.rh-testnet.lighter.xyz` (contains
"api"). Version **`1.1.2`** adds `lighter/endpoint_profiles.py` with the official
`ROBINHOOD_TESTNET` profile and a `SignerClient(chain_id=...)` parameter.

| Field | Value | Confidence |
|---|---|---|
| SDK version to lock | **`lighter-sdk==1.1.2`** | High (official, latest) |
| Wheel filename | `lighter_sdk-1.1.2-py3-none-any.whl` | High |
| Wheel SHA-256 | `3e24211acd06081001e39dece2fa1f10e69405908272a51ce5d70f284175b5a0` | High (downloaded + hashed) |
| sdist filename | `lighter_sdk-1.1.2.tar.gz` | High |
| sdist SHA-256 | `74a1bb777b883e7c90a64f474174522397eae0b591e1d3337e9c6220a32243f9` | High |
| Native signer (linux-amd64) | `lighter/signers/lighter-signer-linux-amd64.so` | High |
| Native signer SHA-256 | `e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9` | High |
| Native signer (windows-amd64) | `lighter-signer-windows-amd64.dll` sha256 `6e5ede71ecc3f74002752421f823d9493459ade7f6e01b37539b5be4c4299b66` | High |
| Source/provenance | OpenAPI-generated SDK published to PyPI as `lighter-sdk` (author "OpenAPI Generator community"); upstream `elliottech/lighter-python` | High |

**`ROBINHOOD_TESTNET` endpoint profile (verbatim from `endpoint_profiles.py`):**

| Field | Value |
|---|---|
| `name` | `robinhood_testnet` |
| `api_url` | `https://api.rh-testnet.lighter.xyz` (matches live probe exactly) |
| `ws_url` | `wss://api.rh-testnet.lighter.xyz/stream` |
| **`chain_id` (signing-domain)** | **`300`** |

For contrast: `ROBINHOOD` (mainnet) = chain_id `466324`, api `https://api.rh.lighter.xyz`;
elliott `MAINNET` = 304; elliott `TESTNET` = 300. RH **mainnet** is 466324, so the
"api ⇒ 304" heuristic in 1.1.1 is wrong for both RH profiles — another reason to
lock 1.1.2 and pass `ROBINHOOD_TESTNET.chain_id` explicitly into `SignerClient`.

**Signing-domain result:** the RH testnet order/API-key signing chain id is
**300**, VERIFIED from the official SDK endpoint profile whose `api_url` matches
the live REST endpoint. This is a **verified public fact**, no longer a blocker.

## Collateral / deposit facts (VERIFIED live from official SDK-defined endpoints)

Sources: `GET /api/v1/assetDetails` and `GET /api/v1/layer1BasicInfo` (both are
official SDK endpoints — `lighter/api/{tokenlist_api,info_api}.py`), probed live.

| Fact | Value | Source | Confidence |
|---|---|---|---|
| Collateral asset | **USDG** (`asset_id=3`), `margin_mode=enabled`, `index_price=1.0` | `assetDetails` | **High (verified live)** |
| Collateral decimals | venue `decimals=6`, `l1_decimals=6` | `assetDetails` | **High** |
| Collateral token L1 address | `0x581f62c0901d4dce2553cb6140dBb4CeE533d834` | `assetDetails.USDG.l1_address` = `layer1BasicInfo` "USDCContract" (field mislabeled; it is USDG) | **High** |
| Deposit contract (ZkLighter) | `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8` | `layer1BasicInfo.contract_addresses[ZkLighterContract]` | **High** |
| Allowance spender | the ZkLighter deposit contract `0x8413Cd5B…` (ERC-20 approve → deposit) | derived from deposit flow | **Med-High** |
| Testnet faucet contract | `0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0` | `layer1BasicInfo.contract_addresses[FaucetContract]` | **High** |
| Gas asset | native ETH on RH chain `46630` (ETH `asset_id=1`, l1_decimals 18) | `assetDetails` + Phase 2 | **High** |
| Deposit method/ABI | ZkLighter deposit ABI (SDK `bridge_api` / `DepositAbi`); exact selector to be locked from the contract ABI | SDK `bridge_api.py` | **Med (mechanism known)** |
| `deposit/networks` (fast-bridge source chains) | Arbitrum One (42161), Avalanche C-Chain (43114), Base (8453) — these are external fast-bridge sources, not required for a native RH-chain deposit | `deposit/networks` | High |

**Deposit path for testnet:** acquire testnet USDG via the FaucetContract
`0xE831a22E…` (operator action), `approve` the ZkLighter contract `0x8413Cd5B…`
as spender for USDG `0x581f62c0…` (6 decimals), then call the ZkLighter deposit
method — all on RH chain `46630`. No fast-bridge required for a same-chain
testnet deposit.

## Result: no vendor-only facts remain

Every venue/protocol fact required for Phases 5–7 is now a **verified public
fact** (chain id, signing domain, markets, decimals, min sizes, nonce/account/
apikeys/orderbook/asset/deposit endpoints, collateral token+contract, faucet).
The remaining items are **operator actions** (faucet claim, deposit tx, key
registration authorization), **secret credentials** (owner wallet key held by
Privy, Lighter API private key inside the signer), and **implementation gaps**
(API→signer dispatch, registration adapter, readiness command) — NOT missing
facts. See `plan6a-live-order-blockers.md` for the corrected classification.

## Required credentials (external — cannot be obtained autonomously)

3. **Lighter testnet API private key** — must be provisioned ONLY into the
   private signer service secret store (`purp-lighter-signer`
   `LIGHTER_API_PRIVATE_KEY`). Never in api/worker/frontend/db/redis/logs/git.
4. **Privy-controlled owner wallet** (private key held by Privy) able to sign the
   Lighter API-key registration (`SignChangePubKey`) — required for Phase 5.
5. **Testnet ETH from the official Robinhood Chain faucet** to fund the owner
   wallet, and **testnet collateral** for the Lighter subaccount — required for
   Phases 5–6.

Items 1–2 are vendor/documentation facts; items 3–5 are credentials/funding that
require the operator (or vendor) and are explicit task "stop conditions." All
independent implementation (submission-dispatch wiring, guard tests, signer
gating, reconciliation, frontend state) proceeds in parallel while these remain
outstanding.
