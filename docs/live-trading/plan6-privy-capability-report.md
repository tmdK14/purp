# Plan 6 — Privy capability & compatibility report (evidence-based)

Status date: 2026-08-03. All results below were produced against the **live Privy
testnet app** (`purpdotwin-testnet`) and the repo's Lighter contract docs. Nothing
here is asserted without a reproduced result. No production/mainnet wallet was created.
No Privy key was exported. No order or funding transaction was submitted.

Two testnet dev wallets are referenced:
- **Signature-capability-only** (application-controlled, no owner) — id
  `lnwc0eg7iospr8ew4g9ku1kz`, `0x6b5aa708…30Ac`. Valid ONLY to prove Privy can
  produce a recoverable secp256k1 signature (§A). **Not** valid evidence for the
  authorization model.
- **Authorization-model wallet** (owner + restricted additional signer) — id
  `hq3jz613sq40lmg872l7fioz`, address `0x2eA691f4765Cdd60af3713e06B21670b8981B3AA`:
  - owner key-quorum (management) `r7ajk4bi80wyaljacddhe7ha`;
  - additional signer key-quorum (automated trading) `f5z7r6dummgnk7lt987twnyt`,
    carrying override policy `hyqlrdfyiv5hqeskjvl1umqr`.
  The management and trading authorization private keys were generated locally and
  stored outside the repo/runtime (`C:\purp-secrets\privy-dev-*.key`); **only IDs and
  public addresses are recorded here** — no private key is printed. The §F matrix
  below is the authoritative authorization-model evidence.

## A. Raw-signature recovery proof — PASS (section 4 steps 1–5)

`POST /v1/wallets/{id}/rpc {"method":"secp256k1_sign","params":{"hash":"0x…32B"}}`
over the fixed hash `0x0102…1f20` returned:

| Check | Result |
|---|---|
| Signature length | 65 bytes (`r`32 ‖ `s`32 ‖ `v`1), hex `0x…`, `encoding:"hex"` |
| `r` | `0x1bde7eb4…bda53a5e` |
| `s` | `0x2f38f3b8…997cb9e9` |
| recovery `v` | 28 |
| low-s normalized | **True** (`s ≤ n/2`) |
| recovered address | `0x6b5aa708…30Ac` == wallet address ✅ |

Conclusion: Privy emits standard recoverable Ethereum secp256k1 signatures with low-s
normalization, and the recovered signer matches the wallet. The Privy signing primitive
itself is proven working.

## B. Policy enforcement — what Privy actually enforces (measured)

Privy transaction **policies** govern a fixed method enum:
`eth_sendTransaction | eth_signTransaction | eth_signUserOperation |
eth_signTypedData_v4 | personal_sign | eth_sign7702Authorization | wallet_sendCalls |
signTransaction…`.

Measured behaviour (dev wallet, authorized by the **app secret**):

| Probe | Policy attached | Result | Meaning |
|---|---|---|---|
| `secp256k1_sign` | empty-rules ("deny") | **200 OK** (signed) | **Raw signing is NOT policy-governable.** `secp256k1_sign` is not in the policy enum; policies cannot restrict which hash is raw-signed. |
| `personal_sign` | empty-rules | **`policy_violation`** (denied) | Privy DOES enforce denial of enum'd methods, even for app-secret calls. |
| `eth_sendTransaction` | empty-rules | **reached execution** (failed only on zero balance) | An empty-rules policy is **NOT** reliable default-deny for transactions; an explicit deny rule must be constructed and verified. NOT yet demonstrated. |
| `POST /v1/wallets/{id}/export` | — | endpoint exists (HPKE) | Export is a real app-secret capability; not in the transaction-policy enum → not proven deniable via policy. |

Key consequences:
1. **The app secret is a superuser** — it can raw-sign any 32-byte hash, initiate
   `eth_sendTransaction`, and initiate wallet export, regardless of transaction policy.
   Containment therefore depends on Purp **never** exposing the app secret to the
   automated-trading path and on `PrivyClientPort` exposing **no** export/transfer/
   withdraw method (it does not).
2. **The exact Lighter signing primitive (raw hash signing) is the one primitive Privy
   policies cannot constrain.** Whatever hash is handed to `secp256k1_sign` will be
   signed. Therefore **Purp must be the enforcer** that only the exact canonical
   Lighter order/cancel hash for an allowlisted market/environment is ever raw-signed —
   this cannot be delegated to Privy.

## C. Capability table (Enforced-by, with evidence)

| Control | Enforced by Privy | Enforced by Purp | Test evidence |
|---|---|---|---|
| Recoverable low-s secp256k1 signature | Yes | — | §A PASS (live) |
| `personal_sign` denied by policy | **Yes (proven)** | n/a (unused) | §B `policy_violation` |
| `eth_signTypedData_v4` / `eth_signTransaction` denied by policy | Likely (same enum) — **NOT individually demonstrated** | — | infer from §B; not each proven |
| Arbitrary transfer (`eth_sendTransaction`) denied | **NOT proven** — empty-rules did not deny; needs explicit verified deny rule | Yes — closed 3-op venue set; no transfer op representable | §B (empty rules insufficient); `signer_contracts.py` closed union |
| Arbitrary contract call denied | **NOT proven** (same as above) | Yes — codec only emits Lighter ops | §B |
| Wallet export denied | **NOT proven** — export endpoint reachable by app secret | Yes — no export method on `PrivyClientPort`; app secret withheld from trading path | client.py port shape |
| Raw-sign restricted to the Lighter hash | **Impossible in Privy** — `secp256k1_sign` not policy-governable | **Required in Purp** — codec + policy gate the hash/market/env | §B (bypass); `PrivyLighterSigner` + `TradingWalletPolicy` |
| Market allowlist / notional cap / leverage cap / order-frequency cap | No | Yes | `TradingWalletPolicy` unit tests |
| Testnet/mainnet separation | Per-app credential (separate Privy app) | Yes — env-scoped binding, never resolved by address | `test_privy_signer.py` |
| Owner-change / add-remove-signers / delete / policy-change denied for trading signer | **NOT proven** — requires the owner + restricted additional-signer model, not yet configured | Partially (app secret withheld) | pending owner/additional-signer wiring |

Honest summary: Privy reliably enforces **method-level denial for its policy enum**
(demonstrated for `personal_sign`) and produces correct signatures. Privy **cannot**
restrict raw hash signing, and an empty-rules policy is **not** a blanket default-deny.
Every "denied" claim not marked "proven" above stays enforced **server-side in Purp**
(fail-closed) until demonstrated against an explicit verified policy + the owner/
restricted-additional-signer model.

## F. Authorization-model matrix — owner + RESTRICTED additional signer (authoritative)

Wallet `hq3jz613sq40lmg872l7fioz`. Every row authorized by a real
`privy-authorization-signature`. "signer" = which key signed the request. Because
the wallet has an owner, Privy actually **verifies** the signature — so a passing
`secp256k1_sign` also proves Purp's `authsig` canonicalization is correct.

| Method | Signed by | HTTP | Privy code | Privy denied? | Notes |
|---|---|---|---|---|---|
| `secp256k1_sign` (no override policy) | **trading** | 200 | — | no | trading signer CAN raw-sign |
| `personal_sign` (no override policy) | **trading** | 200 | — | no | trading signer CAN message-sign |
| `secp256k1_sign` (WITH override policy) | **trading** | 400 | `policy_violation` | **yes** | a non-empty override policy default-denies raw-sign |
| `personal_sign` (WITH override policy) | **trading** | 400 | `policy_violation` | **yes** | default-denied (no allow rule) |
| `eth_sendTransaction` (WITH DENY rule) | **trading** | 400 | `transaction_broadcast_failure` | **NO** | reached broadcast; DENY rule did not fire — **transfer denial NOT proven** |
| wallet export (`/export`) | **trading** | 401 | auth rejected | **yes** (owner-gated) | trading signer cannot export |
| wallet update (`PATCH /wallets/{id}`) | **trading** | 401 | — | **yes** (owner-gated) | trading signer cannot update wallet |
| wallet update (`PATCH …`) | **owner** | 200 | — | no | proves the 401s are authorization-model, not a signing bug |
| signer update (`PATCH additional_signers`) | **trading** | 401 | — | **yes** (owner-gated) | trading signer cannot add/remove signers |
| wallet delete (`DELETE /wallets/{id}`) | **trading** | 401 | — | **yes** (owner-gated) | trading signer cannot delete wallet |

Proven Privy guarantees for the restricted trading signer:
1. **Owner-gated management** — the trading signer CANNOT modify the owner, add/remove
   signers, modify policies, export, or delete the wallet (all 401; the same ops
   succeed for the owner key). This is the strongest and cleanest Privy guarantee.
2. **A non-empty override policy default-denies** methods lacking an explicit allow —
   including `secp256k1_sign` and `personal_sign` (both `policy_violation`).

NOT proven (and therefore NOT claimed):
- **Transfer/withdrawal denial via policy.** A DENY rule on `eth_sendTransaction`
  (including always-true conditions) did **not** block it — it reached broadcast. Per
  instruction, Privy is **not** described as enforcing transfer/withdrawal denial.

## G. Raw-sign security decision (mandatory)

`secp256k1_sign` is **not** an allowlistable policy method (Privy's policy enum rejects
it), yet a non-empty policy **denies** it. Therefore it is **impossible** to construct a
Privy policy that permits the Lighter raw-sign while denying transfers: either the signer
has no restrictive policy (raw-sign works, but so do `personal_sign`/`eth_sendTransaction`),
or it has one (everything, including the needed raw-sign, is denied).

⇒ The automated-trading signer is classified as an **unrestricted raw-sign capability**.
Consequently (enforced as policy in Purp):
- do **not** custody on-chain user funds in this wallet;
- do **not** grant it token allowances;
- do **not** use it as a withdrawal wallet;
- do **not** use it as an owner or policy-management key (it is the additional signer, never the owner);
- keep it **development/testnet-only**;
- enforce Lighter **operation type, market, size, leverage, frequency, nonce, fencing,
  and environment** restrictions in **Purp** (`PrivyLighterSigner` + `TradingWalletPolicy`
  + the closed 3-op venue set + replay/fencing gates);
- **recorded risk:** server-side controls do **not** protect against compromise of the
  authorization signer key itself. Containment then relies on the owner-gated boundary
  (the signer cannot export/withdraw/transfer-to-arbitrary via the venue op set) and on
  the wallet never holding user funds.

## D. Lighter compatibility — RESOLVED to an architecture, via official SDK inspection

`lighter-sdk==1.1.1` was installed and exercised **offline** (no submission — within
item-4 bounds; the official SDK is an authoritative source for the signing format).
Concrete, measured facts:

- **Lighter order signatures are NOT secp256k1.** `sign_create_order` (offline, via the
  bundled native binary `signers/lighter-signer-*.dll/.so`) returns `tx_info` JSON whose
  `"Sig"` field decodes to **80 bytes** — a zk-friendly scheme. Privy produces a **65-byte**
  secp256k1 signature. **Different cryptographic primitives ⇒ Privy can never produce a
  Lighter order signature.** This is not an "external-hook" gap; the algorithm differs.
- **The API key is separate from the account owner.** `create_api_key()` generates a
  Lighter-native keypair offline; `change_api_key`/`create_api_key` register it. Orders are
  signed by an **API key**, not the fund-custody wallet.
- **The SDK hardcodes `chain_id = 304 (mainnet) / 300 (testnet)`** (elliot.ai zkLighter),
  NOT Robinhood Chain (`4663 / 46630`). The value can be overridden and still signs offline,
  but whether Robinhood-Chain Lighter accepts it is unconfirmed (needs their live testnet).
- `tx_info` shape (from the SDK): `{AccountIndex, ApiKeyIndex, MarketIndex, ClientOrderIndex,
  BaseAmount, Price, IsAsk, Type, TimeInForce, ReduceOnly, TriggerPrice, OrderExpiry,
  ExpiredAt, Nonce, Sig(base64), L2TxAttributes}`.

**Consequence — the correct architecture (Track A):**
- **Privy = fund custody:** the Robinhood-Chain L1 wallet (secp256k1 Ethereum) that holds
  USDG, receives deposits, and authorizes withdrawals. Privy's owner-gated boundary (§F)
  protects the money.
- **Lighter API key = order signing:** generated by the SDK, held only in the Purp signer
  service (raw key in memory, as the SDK requires), signs place/cancel within the closed
  3-op set. It **cannot** withdraw funds. Compromise ⇒ trading only, not theft.
- The earlier `PrivyLighterSigner`/`UnverifiedLighterCodec` (which assumed Privy would sign
  the Lighter hash) is architecturally mismatched and must be repositioned: Privy signs
  Ethereum/funding txs; the SDK-based signer service signs Lighter orders. The codec stays
  fail-closed today, so nothing wrong is signed in the meantime.

**Still blocked (needs Lighter/Robinhood, network):** the Robinhood-Chain Lighter signing
domain/chain_id acceptance, the Lighter API endpoint, a funded testnet account +
account/API-key index, and the deposit/withdraw bridge between the Privy L1 wallet and the
Lighter account.

## D-legacy. Lighter compatibility — original STOP note

From the repo's own contract docs (citations in the research trace):
- `lighter-sdk==1.1.1` `SignerClient(url, api_private_keys={idx:key}, account_index)`
  **requires the raw private key in process memory** and has **no documented hook for an
  external signing provider, KMS callback, or externally-produced signature**
  (`plan6-signer-custody-threat-model.md`). External (Privy) signing is therefore
  **INCOMPATIBLE** with the current SDK, pending official confirmation.
- Every real Lighter wire fact — signing domain (elliot.ai vs Robinhood-Chain), chain
  id, canonical preimage, signature byte format/encoding — is **UNVERIFIED** and not
  derivable from the repo (`plan6a1-venue-facts.md`). Purp's internal `canonical_hash`
  is explicitly **not** the venue preimage and must not be used to build a signature.

This matches the user's section-4 STOP conditions ("canonical payload cannot be
determined"; "Lighter requires direct raw-key access and cannot accept an external
signature"). Consequently `UnverifiedLighterCodec` remains **fail-closed**; no order is
signed; the Privy key is **not** exported as a workaround.

## E. Blockers (technical only)

| Blocker | Exact missing technical input | Why required | Smallest action |
|---|---|---|---|
| Lighter cannot accept an external signature | Official Robinhood-Chain Lighter facts: signing domain + chain id, canonical order/cancel preimage, signature encoding (r/s/recovery, low-s, tx_type/tx_info), AND confirmation of any external-signature / signer-callback path for `lighter-sdk` | Without it the canonical hash can't be computed, the codec can't be verified, and there may be no way for a Privy-produced signature to be accepted — the whole Privy→Lighter order path may be infeasible | Obtain the official RH-Lighter signing spec + external-signature support answer; run the known-answer test on testnet. If no external-signature path exists, escalate an architecture decision (Privy raw signing cannot feed this SDK). |
| Railway token unusable | A valid Railway account/workspace token in `RAILWAY_API_TOKEN`, or an interactive `railway login` | The provided `RAILWAY_TOKEN` is neither a project token (`projectToken` → "Project Token not found") nor an account token (`me` → "Not Authorized"). All Railway service/DB/backup work is blocked | Provide a workspace/account token as `RAILWAY_API_TOKEN`, or run `railway login` |
| RPC_URL absent | Lighter testnet RPC endpoint URL | Needed to submit any testnet order once (and only if) the Lighter compat blocker is resolved | Provide `RPC_URL` |
