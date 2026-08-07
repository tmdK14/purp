# Plan 4 — Unresolved Testnet Deposit Boundary (Decision Record)

**Status:** OPEN / BLOCKED_REQUIRED. This is a hard blocker for any testnet
deposit-intent construction. It does not block Plan 4 code that is fixture-driven
and fails closed on unverified registry entries.

## The discrepancy (evidence 2026-08-01, [LIVE])
1. Robinhood Chain **testnet RPC** reports chain id **46630** (`0xb626`).
2. Lighter **testnet** `layer1BasicInfo` reports L1 **chainId 123456**.
3. The reported **testnet USDG** address `0x581f62c0901d4dce2553cb6140dBb4CeE533d834`
   has **no bytecode** on the 46630 RPC (`eth_getCode` → `0x`).
4. The reported **testnet ZkLighter** address
   `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8` and **Faucet**
   `0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0` are likewise not confirmed on 46630.

**Conclusion:** the RH-testnet Lighter's deposit contracts are anchored to a
**different L1 (chain 123456)** than the RH testnet application chain (46630). The
correct testnet deposit target is **not yet known**.

## Decisions of record
- **D-1:** Do **not** guess which chain or contract receives a testnet deposit.
- **D-2:** Do **not** build a deposit intent using the unresolved testnet
  address. All testnet registry entries are `UNVERIFIED`.
- **D-3:** Deposit-intent generation **fails closed** unless every required
  registry entry is `VERIFIED` and internally consistent (chain id ↔ RPC ↔
  contract code hash ↔ token `symbol()`/`decimals()`).
- **D-4:** Mainnet and testnet registry records are **independently** verified;
  mainnet verification does not imply testnet verification.

## Required external resolution (BLOCKED_REQUIRED)
Before flipping any testnet registry entry to `VERIFIED`:
1. Identify the authoritative RPC endpoint and chain id for L1 **123456** (the
   chain the testnet ZkLighter/USDG are deployed on).
2. Confirm on that chain: testnet ZkLighter `eth_getCode`; testnet USDG
   `eth_getCode`, `symbol()`, `decimals()`; faucet behavior.
3. Confirm the deposit `approve`/`deposit` selectors and event signature against
   the deployed ABI.
4. Record all of the above as a `VERIFIED` registry entry with an evidence hash
   and verification timestamp; append the evidence to
   [plan4-funding-contract-evidence.md](plan4-funding-contract-evidence.md).

Until then, testnet deposit construction remains disabled by the fail-closed
registry, and the real RH testnet USDG deposit gate stays BLOCKED_REQUIRED.
