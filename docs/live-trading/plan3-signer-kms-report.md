# Plan 3 — Pinned-SDK Signing Report & KMS Feasibility

**Date:** 2026-08-01
**Pinned SDK:** `lighter-sdk==1.1.1` (confirmed against the `v1.1.1` git tag of `elliottech/lighter-python`)
**Branch:** `live-trading/plan-3` (from Plan 2 head `6fb7c401`)
Provenance tags: **[DOC]** official docs, **[SDK 1.1.1]** pinned tag source, **[LIVE]** live endpoint, **[INFER]** needs testnet verification.

## 1. Signing engine & key representation [SDK 1.1.1]

- `SignerClient(url, account_index, api_private_keys: Dict[int, str])`. The raw
  private key **hex string** is held in `self.api_key_dict` for the client's
  lifetime. Keys are Python `str` — immutable, so **cannot be reliably
  zeroized** in CPython.
- Signing is performed by a **Go-compiled C binary** via `ctypes`
  (`get_signer()`); it allocates and frees its own memory (`__signer.Free`).
  KMS cannot produce a Lighter signature — the signature scheme is Lighter's,
  not a KMS-supported primitive.
- **Consequence:** full-HSM containment and HSM-backed signing are both
  impossible with this SDK. Only **envelope-decrypt-into-isolated-memory**
  (design option C) is viable.

## 2. Order signing methods [SDK 1.1.1]

- `sign_create_order(market_index, client_order_index, base_amount, price,
  is_ask, order_type, time_in_force, reduce_only, trigger_price, order_expiry,
  *, integrator_*, api_key_index, ...)` → `(tx_type, tx_info, tx_hash, error)`.
- `create_order(...)` = `sign_create_order` then `send_tx(tx_type, tx_info)`.
- `sign_cancel_order(market_index, order_index, ...)`.
- `sign_cancel_all_orders(time_in_force, timestamp_ms, cancel_all_market_index, ...)`.
- `send_tx(tx_type, tx_info)` transmits an already-signed blob.
- LIMIT=0, IOC=0 (contract §4/§5).

## 3. Forbidden methods on the SAME client [SDK 1.1.1]

All of these exist on `SignerClient` and MUST be structurally unreachable in the
Purp signer wrapper (transaction allowlist, §7 of the pre-execution report):
- `sign_withdraw(asset_index, route_type, amount, ...)` — **needs only the API
  key** (no L1 key) → an API key can sign a secure withdrawal to the owner L1.
- `sign_transfer(eth_private_key, ...)`, `sign_change_api_key(eth_private_key,
  ...)` — need the **L1 wallet key** (Purp never holds it).
- `sign_create_sub_account`, `sign_update_leverage`, `sign_update_margin`,
  `sign_mint_shares`, `sign_burn_shares`, `sign_stake_assets`,
  `sign_unstake_assets`, `sign_approve_integrator`, `sign_modify_order`,
  `sign_create_public_pool`, `sign_update_public_pool`,
  `sign_update_account_config`, `sign_update_account_asset_config`.

## 4. Provisioning / read tokens [SDK 1.1.1] / [DOC]

- `create_api_key()` → `(private_key_str, public_key_str, error)` (generation).
- Associating a key with the account requires an **L1 wallet signature**
  (`ChangePubKey` / `sign_change_api_key(eth_private_key, ...)`) — a **user
  action**; Purp never receives the L1 private key.
- `create_auth_token_with_expiry(deadline, api_key_index)` — read tokens, ≤8h.
- Nonce is per-API-key; `nextNonce` is **public on RH testnet** [LIVE].

## 5. Signing-domain / chain_id — MUST VERIFY [INFER]

- The SDK sets `self.chain_id = 304 if ("mainnet" in url or "api" in url) else
  300`. `https://api.rh-testnet.lighter.xyz` contains `"api"` → resolves to
  **304** (the mainnet value) even though it is testnet.
- **This heuristic is NOT authoritative** for the Robinhood Chain Lighter
  signing domain. Plan 3 makes the signing domain / chain_id **explicit and
  per-environment**, and adds a release gate that **refuses to sign** until the
  configured domain has been verified by a controlled testnet
  signature-validity test (Decision D). No mainnet signing on a testnet-verified
  value; mainnet needs independent evidence.

## 6. KMS envelope design (GCP, Decision A/B)

Option C only. Envelope hierarchy:
1. One symmetric **Cloud KMS key per environment** (testnet/mainnet key rings;
   the KEK never leaves Cloud KMS).
2. One per-agent **DEK**.
3. **AES-GCM** encryption of the Lighter private key under the DEK.
4. Encrypted DEK stored **with** the wrapped credential (never plaintext).
5. **KMS encryption context binding**: environment, agent id, subaccount index,
   credential version, signer-policy version — asymmetric-context so a wrapped
   credential cannot be decrypted under the wrong binding.
6. Plaintext DEK + private key exist **only during signing**, inside a
   short-lived signer child process.
7. No plaintext to disk/DB/queue/logs/traces/crash dumps.

**Memory boundary:** because Python `str` cannot be reliably zeroized, use
**process lifetime** as the clearing boundary — a short-lived child signer
process that unwraps, signs, submits, and exits (or a bounded request-count /
max-lifetime child). Never keep an unwrapped key in a long-lived web process.
Zeroization remains best-effort; full signer-host compromise can expose
in-memory authority (documented limitation).

## 7. Sign-AND-submit inside the boundary (Decision: critical correction)

The signer never returns a signed transaction. Flow:
`SignerRequest → independent policy + fencing validation → KMS unwrap in
short-lived process → Lighter sign → immediate sendTx from inside the signer →
authoritative receipt → discard signed tx + key material → sanitized
SignerDecision`. `SignerDecision` returns only: request id, decision, reject
code, venue tx hash/reference, client order index, acknowledgement state,
policy version, ruleset version, sanitized audit reference. It never returns or
persists the signed tx / raw `tx_info` / raw key / plaintext DEK / read token /
full SDK response. The Plan 2 `VenueSubmissionGateway` moves **behind** the
signer boundary and is not callable by the public API or ordinary workers.

## 8. GCP deployment / real-signing note

Real testnet signing (API-key registration, chain-id verification, unwrap/
sign/submit, reduce-only exit, cancel/cancel-all, revocation) requires the
isolated signer **deployed inside the GCP testnet boundary** (Confidential VM,
private VPC, Cloud KMS key + service account). Per Decision A, the testnet
credential is provisioned **only after** deployment + verified signing domain +
passing release gates. That deployment + live signing is a **deployment-time
step** outside the local build/test environment; Plan 3 delivers the code,
release gates, GCP/deploy configuration, and a chain-id verification harness,
and keeps real signing gated closed until executed in GCP.
