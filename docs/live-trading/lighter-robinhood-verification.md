# Official Lighter / Robinhood Chain Verification Report

**Date of verification:** 2026-08-01
**Verified by:** Live HTTP requests against official documentation and production/testnet endpoints.
**Purpose:** Pre-implementation verification required by the approved design
specification (`2026-07-31` design, §14) and the Plan 2 global constraint
"Verify current official Lighter schemas before coding." No repository
configuration was used as proof; every fact below was independently retrieved
from official sources on the verification date.

## 1. Summary

The approved product premise is **confirmed**: a dedicated "Robinhood Chain
Lighter" deployment exists, uses **USDG** as base collateral, settles against
contracts on **Robinhood Chain** (chainId 4663 mainnet / 46630 testnet), and is
driven by the same zkLighter API/SDK stack as the original Ethereum-anchored
Lighter deployment.

Two design-relevant gaps were found (see §8): fee-collection transfers require
the user's wallet key, and venue API keys cannot be scoped to exclude
secure withdrawals. Neither affects Plan 1.

## 2. Deployments and endpoints

| Item | Value | Evidence |
|---|---|---|
| Original Lighter API (mainnet) | `https://mainnet.zklighter.elliot.ai` | apidocs.lighter.xyz "Get Started" |
| **Robinhood Chain Lighter API (mainnet)** | `https://api.rh.lighter.xyz` | Lighter web-app client configuration; live `GET /api/v1/systemConfig` → HTTP 200 JSON |
| **Robinhood Chain Lighter API (testnet)** | `https://api.rh-testnet.lighter.xyz` | rhctestnet.lighter.xyz client configuration; live `GET /api/v1/systemConfig` → HTTP 200 JSON |
| RH Chain Lighter web app (mainnet) | `https://robinhoodchain.lighter.xyz` | Lighter app bundle |
| RH Chain Lighter web app (testnet) | `https://rhctestnet.lighter.xyz` | Lighter app bundle |
| Robinhood Chain RPC (mainnet) | `https://rpc.mainnet.chain.robinhood.com` | live `eth_chainId` → `0x1237` (4663); `web3_clientVersion` → `nitro/v3.11.3-rc.8` (Arbitrum Nitro) |
| Robinhood Chain RPC (testnet) | `https://rpc.testnet.chain.robinhood.com` | live `eth_chainId` → `0xb626` (46630) |
| Robinhood Chain explorer | `https://explorer.mainnet.chain.robinhood.com` | live HTTP 200 |

## 3. Settlement and collateral

- `GET https://api.rh.lighter.xyz/api/v1/layer1BasicInfo` (2026-08-01):
  - `chainId: 4663` (Robinhood Chain mainnet)
  - `ZkLighterContract: 0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d`
  - Base-collateral contract (API label `USDCContract`):
    `0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168` — this is USDG on Robinhood
    Chain. **Note:** the API field name is `USDCContract` on both deployments;
    adapters must not infer the token symbol from this field name.
- docs.lighter.xyz (Multi-Asset Margin → Supported Collateral Assets):
  "USDC (Lighter) and USDG (Robinhood Chain Lighter) remain the base
  collateral and are always valued at 100% with no liquidation fee or supply
  cap." SPY and USO are additionally margin-enabled on Robinhood Chain Lighter
  (50% LTV / 75% LT / 95% LF).
- Robinhood newsroom (2026-07-01, "Robinhood Accelerates Global Expansion with
  Robinhood Chain Mainnet, Stock Tokens, Agentic Trading and New Suite of DeFi
  Products"): perpetual futures on Lighter natively integrated with Robinhood
  Chain and the Robinhood Wallet.
- Architecture (docs.lighter.xyz "Technical Architecture: Lighter Core"):
  zk-proof-anchored settlement on the host chain; sequencer provides soft
  finality; a priority request queue / Escape Hatch on L1 guarantees exit.
  Reconciliation must treat sequencer acknowledgements as soft until reflected
  in authoritative account/order/trade queries.

## 4. Account and subaccount model

- One master account per L1 (EVM) wallet; multiple **sub-accounts** under the
  same wallet, each with its own integer `account_index`.
- Account creation is deposit-driven; indexes are discoverable via
  `accountsByL1Address` or the L1 contract's `addressToAccountIndex`.
- **Per-agent isolation** (design §4) maps to: one dedicated sub-account
  (dedicated `account_index`) + one dedicated API key per agent. Supported.

## 5. API keys

- Up to 256 key indexes per account/sub-account; indexes 0–3 reserved for
  Lighter's own UIs (get-started page says 0–1; the API-keys page says 0–3 —
  treat 0–3 as reserved). Each key has its own public/private keypair and nonce.
- Creating a key does not require the L1 key; **binding it to the account does**
  (SDK flow or the L1 `ChangePubKey` mechanism). Rotation/revocation is
  performed by replacing/removing the key registration at a given index.
- Auth tokens are derived from the API private key, max expiry 8 hours,
  structure `{expiry_unix}:{account_index}:{api_key_index}:{random_hex}`.
- Read-only tokens exist with separate create/revoke endpoints
  (`tokens`, `tokens_revoke`).
- Nonce per key; sequential unless `SkipNonce` is used.

## 6. Order types (mapping to the protected-order policy)

Official order types (docs.lighter.xyz "Order Types & Matching"):

- Limit orders with Time-in-Force: **Good 'Til Time** (expiry) and
  **Immediate or Cancel**.
- **Reduce-Only** execution option for market and limit orders: position can
  only move toward zero; excess remainder is cancelled at zero.
- Post-only, SL/TP (trigger), TWAP, and unrestricted market orders also exist.

Mapping for Purp V1:
- "Marketable limit order" = limit order with explicit calculated limit price
  + IOC (or short GTT with cancel-after-timeout).
- "Reduce-only marketable limit" = the same with the reduce-only flag.
- Unrestricted market orders, TWAP, SL/TP, and resting orders without expiry
  are **out of policy** and must be rejected at intent construction, risk
  evaluation, and signer policy layers.

## 7. Funding, deposits, withdrawals, reconciliation APIs

- Deposits: ERC-20 `approve` + `deposit` on the ZkLighter contract, signed by
  the **user's wallet** on the host chain. On Robinhood Chain the contract is
  `0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d` (exact method selectors to be
  re-verified against the deployed contract in Plan 4).
- Withdrawals: "secure withdrawals" go **only to the account's own L1
  address** and can be signed by an API key; fast withdrawals and transfers to
  other L1 addresses **require the user's Ethereum wallet key**.
- Reconciliation-relevant read APIs (all present on the RH deployment's
  zkLighter API): `account`, `accountsByL1Address`, `accountActiveOrders`,
  `accountInactiveOrders`, `accountOrders`, `trades`, `positions` (explorer),
  `deposit_history`, `transfer_history`, `withdraw_history`, `nextNonce`,
  `orderBooks`/`orderBookDetails` (precision metadata: size/price decimals,
  min base/quote amounts), `assetDetails`.

## 8. Design-relevant gaps (decision reports required before later plans)

1. **Fee collection (blocks Plan 4 design, not Plan 1).** Transfers to a
   different L1 address require the user's wallet private key. A Purp-held
   venue credential cannot autonomously move collected fees from the agent
   subaccount to Purp's fee recipient. The design's "narrowly scoped
   fee-collection authorization" (§9) has no direct venue primitive; a
   decision report must select a mechanism (user-signed settlement,
   contract-mediated escrow, or equivalent) before Plan 4 implementation.
2. **No venue-side no-withdrawal key scope (Plan 3 compensating control).**
   Venue API keys can sign secure withdrawals (only to the owner's own L1
   address, so funds cannot be diverted to third parties). The design's
   prohibition of agent withdrawal authority (§4) must therefore be enforced
   entirely inside Purp's isolated signer policy, which must refuse to sign
   withdrawal/transfer transaction types. Record as a compensating control in
   the threat model.

## 9. SDK

- `lighter-sdk` (Python) / `lighter-go` drive both deployments; the base URL
  is a constructor parameter (`lighter.ApiClient(Configuration(host=...))`,
  `lighter.SignerClient(url=..., api_private_keys={index: key},
  account_index=...)`). Lighter's own web clients use the same generated API
  client against `api.rh.lighter.xyz` / `api.rh-testnet.lighter.xyz`.
- The repository pin (`lighter-sdk==1.1.1`) must be re-validated against the
  RH endpoints during Plan 2 (recorded fixtures + testnet smoke test).
