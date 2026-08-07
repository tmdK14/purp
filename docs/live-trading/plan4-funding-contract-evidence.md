# Plan 4 — Funding-Contract Evidence (as of 2026-08-01)

**Purpose:** independent, source-of-record evidence for the Robinhood Chain USDG
funding contracts consumed by Plan 4. Every fact below was retrieved from a
**live endpoint or on-chain call on 2026-08-01** from the working environment.
**Repository configuration is not evidence.** This document is the human-readable
companion to the machine-enforced verified-contract registry (see
`apps/api/app/trading/funding/registry.py`, to be built) and to
[plan4-unresolved-testnet-deposit-decision.md](plan4-unresolved-testnet-deposit-decision.md).

## Provenance tags
- **[LIVE]** independently retrieved from the live chain/API on 2026-08-01.
- **[OFFICIAL]** official Lighter/Robinhood documentation (see
  [lighter-robinhood-verification.md](lighter-robinhood-verification.md)).
- **[PINNED-SDK]** behavior of pinned `lighter-sdk==1.1.1`.
- **[UNRESOLVED]** must be verified externally before dependent code is trusted.

## 1. Chains and endpoints [LIVE]

| Item | Mainnet | Testnet |
|---|---|---|
| RH RPC `eth_chainId` | `0x1237` = **4663** | `0xb626` = **46630** |
| Lighter API host | `https://api.rh.lighter.xyz` | `https://api.rh-testnet.lighter.xyz` |
| RH RPC | `https://rpc.mainnet.chain.robinhood.com` | `https://rpc.testnet.chain.robinhood.com` |
| RH chain client | Arbitrum Nitro (`nitro/v3.x`) | — |
| Mainnet liveness | block ≈ `0x17d5f05` (~24.9M), gasPrice ≈ `0x13bac80` (~0.02 gwei) | — |

## 2. Lighter `layer1BasicInfo` [LIVE]

**Mainnet** `GET https://api.rh.lighter.xyz/api/v1/layer1BasicInfo`:
- `chainId: 4663`
- `ZkLighterContract: 0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d`
- `USDCContract` (= USDG): `0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168`

**Testnet** `GET https://api.rh-testnet.lighter.xyz/api/v1/layer1BasicInfo`:
- `chainId: 123456`  ⚠ **does not match the RH testnet RPC chain 46630**
- `ZkLighterContract: 0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8`
- `USDCContract` (= USDG): `0x581f62c0901d4dce2553cb6140dBb4CeE533d834`
- `FaucetContract: 0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0`

> The API field is named `USDCContract` on **both** deployments. Adapters MUST
> NOT infer the token symbol from this field name; pin the address and verify
> `symbol()`/`decimals()` on-chain.

## 3. USDG token [LIVE] (mainnet)

- `decimals()` → `0x…06` = **6 decimals**.
- `symbol()` → ABI string **"USDG"**.
- `eth_getCode` → non-empty (proxy bytecode present).
- **Therefore 20 USDG = `20_000_000` base units** (creation fee).

## 4. ZkLighter contract [LIVE] (mainnet)
- `eth_getCode(0x94bA…fF9d)` → non-empty (contract present).

## 5. Deposit / withdrawal semantics [OFFICIAL]
- **Deposit:** ERC-20 `approve(spender = ZkLighter, amount)` then a
  `deposit`-family call on the ZkLighter contract, **signed by the user's own
  wallet** on the host chain.
- **Withdrawal:** "secure withdrawals" go **only to the account's own L1
  address** and can be API-key signed; transfers to other L1 addresses **require
  the user's Ethereum wallet key**. (Reinforces the Plan 3 signer prohibition on
  withdrawal/transfer tx types.)
- **SDK:** `lighter-sdk==1.1.1` [PINNED-SDK]; no existing deposit/withdraw source
  in the repo (greenfield).

## 6. UNRESOLVED — verify externally before dependent code is trusted
- **A (testnet deposit L1):** testnet USDG `0x581f…d834` has **no bytecode on the
  RH testnet RPC (46630)** [LIVE]; testnet `layer1BasicInfo.chainId = 123456`.
  Resolve the correct testnet deposit RPC/chain, USDG `decimals()`/`symbol()`,
  and faucet chain. See the dedicated decision record.
- **B (deposit ABI):** exact `approve`/`deposit` selectors, argument order/units,
  deposit event/log signature — verify against the deployed ZkLighter ABI (proxy
  → resolve implementation) + pinned SDK.
- **C:** minimum deposit/withdrawal amounts, `assetDetails` precision.
- **D:** finality assumptions (Nitro soft finality vs L1 settlement; reorg depth)
  and Lighter crediting latency/semantics.
- **E:** gas-token identity/symbol and whether a separate gas balance is required.
- **F:** contract upgradeability / address-discovery authority.

## 7. Registry mapping
Each row above becomes a versioned registry entry with fields: environment,
chain id, RPC identifier, token symbol, token address, token decimals, ZkLighter
address, deposit method + selector, contract-code hash, discovery source,
verification timestamp, evidence hash, status
(`UNVERIFIED|VERIFIED|REVOKED|SUPERSEDED`). Mainnet USDG/ZkLighter code hashes and
`decimals()` are confirmable now; **all testnet entries remain `UNVERIFIED` until
UNRESOLVED-A is externally resolved.** Deposit-intent generation fails closed
unless every required entry is `VERIFIED` and internally consistent.
