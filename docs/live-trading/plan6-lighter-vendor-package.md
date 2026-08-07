# Robinhood-Lighter integration — vendor escalation package (testnet)

Self-contained package to hand Robinhood/Lighter. It states what we have already
established from the official SDK (so answers can be precise) and lists only the
unresolved Robinhood-specific facts. We are integrating on **testnet** with Privy for
L1 custody and the Lighter SDK for order signing; all submission/funding is disabled.

## What we've established from the official SDK (offline)
- `lighter-sdk` 1.1.1 and 1.1.2 inspected offline (evidence:
  `plan6-lighter-sdk-evidence.md`, `plan6-lighter-sdk-1.1.1-vs-1.1.2.md`).
- API keypair from `GenerateAPIKey()` is **40-byte private / 40-byte public** (Lighter-native,
  not secp256k1). Order/cancel/withdraw signatures are **80-byte** L2 `Sig` (no L1 signature).
- The **API key alone** signs create/cancel/cancel-all **and withdraw** (tx_type 13);
  `transfer` and `change_api_key` require the **owner Ethereum key**.
- SDK-derived Lighter chain/domain id: **1.1.1 → 304** for `api.rh-testnet.lighter.xyz`
  (its `"api"`-substring heuristic forces mainnet 304); **1.1.2 → 300** for the same host,
  and shows `api.rh.lighter → 466324`. These Lighter domain ids differ from the EVM chain id
  (testnet **46630** / mainnet **4663**), confirmed via `eth_chainId` on
  `rpc.testnet.chain.robinhood.com` = `0xb626` (46630). `SignCreateOrder` takes **no**
  chain_id argument; it is passed only via `CreateClient`.

## Unresolved Robinhood-specific questions
1. Official **Robinhood Lighter testnet API base URL** (REST + WebSocket).
2. **Supported SDK + version** for Robinhood Chain — is `lighter-sdk==1.1.2` correct, and
   which Lighter **domain id** does the Robinhood testnet sequencer expect (300 vs 304 vs
   another)? Is the 1.1.1→1.1.2 change (304→300) the intended behaviour?
3. Relationship between EVM chain id **46630** and the Lighter domain id — do both apply,
   and where does the domain id enter the signed order message?
4. **Account creation** + **account-index** allocation on the Robinhood deployment.
5. **API-key index** allocation; **subaccount** support and semantics.
6. API-key **registration** flow (we see owner-signed `SignChangePubKey`), **rotation**, and
   **revocation** — what signs each, and how is revocation confirmed on-venue?
7. **Withdrawal permissions**: confirm an API-key-signed withdrawal is accepted and is
   **constrained to the account's original L1 address** (no attacker redirection). List any
   other API-key-signable operation that moves or risks collateral.
8. **Nonce** behaviour (per API key? `nextNonce`? increment/replay rules).
9. **Asset index** for testnet; **USDG** token address + **decimals**.
10. **Deposit contract**, **allowance spender**, **deposit finality**; **withdrawal route**.
11. **Testnet funding source** (faucet / how to obtain testnet USDG).

We will run a minimal testnet order + withdraw round-trip once these are confirmed. We will
**not** register a key or submit any transaction before confirmation.

## Attachments (in-repo evidence)
- `docs/live-trading/plan6-lighter-sdk-evidence.md`
- `docs/live-trading/plan6-lighter-sdk-1.1.1-vs-1.1.2.md`
- `docs/live-trading/plan6-signer-threat-model.md`
