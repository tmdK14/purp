# Privy Authentication & Wallet Integration — Design (V1, Hybrid)

- **Status:** Approved architecture. Design document only — no implementation plan, no code changes yet.
- **Date:** 2026-07-29
- **Scope:** `purp-app` (static Next.js frontend) + `purp/apps/api` (FastAPI backend).
- **Goal:** Better login/onboarding UX (email/social login, mobile-friendly wallet connection, optional Privy embedded wallet, existing external wallets) **without** replacing Purp's identity model.

---

## 1. Summary & guiding decision

Integrate Privy as the **client-side login + wallet layer** in front of Purp's **existing** authentication. Privy authenticates the user and produces a selected EVM wallet; that wallet signs Purp's existing EIP-191 nonce; the FastAPI backend verifies **both** the Privy tokens and the wallet signature, then mints the **existing opaque Purp session** and stores only its hash. All existing protected endpoints, `require_principal`, and the `Principal` interface remain unchanged.

**Integration model: Hybrid (C).** Privy identity feeds a one-time server-side exchange; the internal system keeps using the wallet address as the ownership principal.

**Non-goals (V1):**
- Not making the Privy DID the canonical user id (deferred to Phase 3).
- Not migrating `owner_address` columns.
- Not sending Privy access tokens to any endpoint other than the exchange.
- Not touching the Hyperliquid/Lighter execution custody system (`PURP_EXECUTION_KEY_*`, `app/services/execution.py`). Privy login wallets and Purp agent-execution keys remain **separate systems**.
- No Privy delegated wallets, authorization-key wallets, or server-controlled Privy signing.
- Solana wallets are not supported as Purp ownership principals.

### Current-state anchors (verified against code)

- Nonce issuance / EIP-191 verification / opaque session mint: `app/services/auth.py` (`issue_nonce`, `verify_signature`, `require_principal`, `Principal`).
- Auth routes: `app/api/routes_auth.py` (`POST /auth/nonce`, `POST /auth/verify`, `GET /auth/me`).
- Session/nonce tables: `app/models.py` (`AuthNonce` → `auth_nonces`, `UserSession` → `user_sessions`, `AuditEvent` → `audit_events`).
- `user_sessions` already has a `revoked_at` column checked by `require_principal`; **no user-session logout endpoint exists yet** (only API-key revoke in `app/v1/`).
- Frontend auth: `purp-app/lib/wallet.ts` (`useWallet`), `purp-app/lib/api.ts`, `purp-app/components/connect-wallet.tsx`. `purp-app` is `output: "export"` (Cloudflare Pages) — **no server runtime**, so all Privy server verification lives in FastAPI.

### Verified Privy facts driving the design

- **Access token:** ES256 JWT; claims `sid, sub, iss (=privy.io), aud (=app id), iat, exp`. **No `linked_accounts`.**
- **Identity token:** ES256 JWT; contains **`linked_accounts` as a stringified JSON array** (must be JSON-parsed; a "lightweight" subset) plus `custom_metadata`, `sub, iss, aud, iat, exp`. **Must be enabled in the Privy dashboard.** Standard header: `privy-id-token`.
- **Verification key:** a single static per-app verification key exported from the Privy dashboard. **No official JWKS URL.** Privy docs are internally inconsistent about the key type ("Ed25519" vs ES256/P-256), so the key type **must not be labeled** in this design until the real app key is inspected via a spike. **Accept only `alg = ES256` tokens.**
- **No official Privy Python SDK.** Local verification needs only the public verification key + a maintained JWT library (implementation choice: PyJWT + `cryptography`, to be confirmed by the spike). Local verification is **network-free**.
- **`PRIVY_APP_SECRET`** is required **only** for the server REST API (`GET /v1/users/{did}`, HTTP Basic). It is **not** required for local token verification.
- **No documented server-side revocation of Privy tokens.** Privy relies on short TTLs + refresh-token invalidation at logout. Therefore the **Purp session is the credential Purp can revoke.**

---

## 2. Exact sequence diagram

```
CLIENT (purp-app, static export, hostile)                 BACKEND (FastAPI /apps/api)                 PRIVY (external IdP)
─────────────────────────────────────────                ───────────────────────────                 ───────────────────
1. Privy login (email / social / external / embedded) ───────────────────────────────────────────────►  authenticate
                                                                                                         issue session
2. await refreshUser()                              ◄──────────────────────────────────────────────────  fresh user + linked_accounts
3. accessToken   = await getAccessToken()           ◄──────────────────────────────────────────────────  ES256 access token
   identityToken = await getIdentityToken()         ◄──────────────────────────────────────────────────  ES256 identity token (privy-id-token)
   (use ONLY documented SDK APIs; not user.identityToken unless the installed SDK documents it)
4. Select active EVM wallet A.
   GUARD: A MUST appear in verified linked_accounts (ethereum).
   If A is merely *connected* (not linked): run Privy linking flow,
   then refreshUser() + re-fetch identity token, THEN continue.
5. POST /auth/nonce { address: A }  ───────────────►  issue_nonce()  (REUSED, unchanged)
                                    ◄───────────────  { nonce, message }
6. signature = signMessage(message) with wallet A
   (embedded and external EVM wallets use the identical path)
7. POST /auth/privy/exchange  ─────────────────────►
      Headers:
        Authorization: Bearer <Privy ACCESS token>
        privy-id-token: <Privy IDENTITY token>
      Body: { address: A, nonce, signature }
                                                       ── verification (NO DB writes yet) ──
                                                       a. Verify ACCESS token: alg=ES256, sig,
                                                          iss=privy.io, aud=PRIVY_APP_ID, exp,
                                                          iat(+skew), sub present. did_a = sub.
                                                       b. Verify IDENTITY token: same checks.
                                                          did_i = sub. Require recent iat
                                                          (<= PRIVY_IDENTITY_MAX_AGE_SECONDS, default 300).
                                                       c. Require did_a == did_i.
                                                       d. linked = json.loads(identity.linked_accounts);
                                                          collect ethereum linked wallets.
                                                       e. Require normalize(A) ∈ linked ethereum wallets
                                                          (LINKED, not merely connected).
                                                       f. Verify nonce (exists, matches A, unexpired,
                                                          unused) + EIP-191 recover → recovered.
                                                       g. Require recovered == normalize(A) == requested.
                                                       ── single serialized DB transaction ──
                                                       h. Lock nonce row; re-check unused/unexpired.
                                                          Read/insert privy_identities binding.
                                                          • match  → consume nonce, mint UserSession,
                                                                     audit auth.privy.login, COMMIT → 200
                                                          • conflict → consume nonce, NO session,
                                                                     NO binding change,
                                                                     audit auth.privy.primary_mismatch,
                                                                     COMMIT → 409 PRIMARY_WALLET_MISMATCH
                                    ◄───────────────  200 { token, address:A, scopes, expires_at }
                                                       (Privy tokens NEVER stored server-side)
8. Store Purp opaque token → Authorization: Bearer on ALL other endpoints.
   require_principal + Principal UNCHANGED.
```

`Authorization: Bearer` carries the **Privy access token only on `/auth/privy/exchange`**. Every other Purp endpoint continues to carry the **Purp opaque session token** — no collision because the exchange endpoint is separate.

---

## 3. Token & trust boundaries

### Trust zones

| Zone | Trusted for | Never trusted for |
|------|-------------|-------------------|
| **Client (`purp-app`, static, hostile)** | nothing authoritative; holds tokens only in transit | any address/identity claim |
| **Privy (external IdP)** | identity assertions **after** ES256 signature + iss/aud/exp/iat/sub verification; custodies the user-controlled embedded key | Purp ownership decisions |
| **Purp backend (FastAPI)** | sole authority: token verify + linked-wallet association + EIP-191 verify + session mint + revocation | — |

### Token lifecycle

- **Privy access token** — ES256 JWT, short-lived (trust the `exp` claim; do not hardcode). Verified once at exchange. **Never stored.** After exchange it is never used again by Purp.
- **Privy identity token** — ES256 JWT carrying stringified `linked_accounts`. Verified once at exchange; `iat` must be recent (≤ `PRIVY_IDENTITY_MAX_AGE_SECONDS`, default 300s). **Never stored.** Sent via `privy-id-token` header.
- **Privy refresh token** — opaque, SDK-managed on the client. **Never sent to or stored by the backend.**
- **Purp nonce** — single-use, 300s TTL, SHA-256 hashed, consumed per §5 nonce policy.
- **Purp opaque session token** — `secrets.token_urlsafe(48)`; only its SHA-256 hash persisted; `auth_session_ttl_hours` expiry; **revocable** via `revoked_at`. The only long-lived Purp credential.

### Required claim validation (both Privy tokens)

- `alg` **exactly** `ES256` (reject any other algorithm; no `alg` downgrade/`none`).
- Signature valid against the app verification key.
- `iss` **exactly** `privy.io`.
- `aud` **exactly** `PRIVY_APP_ID`.
- `exp` in the future.
- `iat` valid within a small clock-skew allowance; identity token `iat` additionally ≤ `PRIVY_IDENTITY_MAX_AGE_SECONDS`.
- `sub` present; access-token `sub` == identity-token `sub`.

Fail **closed** on any failure. Local verification requires no network; only the optional REST fallback (`GET /v1/users/{did}`) can produce a retryable "auth service unavailable" condition.

### Secret placement

- **Public / frontend:** `NEXT_PUBLIC_PRIVY_APP_ID`, `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED` (explicit enablement flag).
- **Backend only:** `PRIVY_APP_ID`, `PRIVY_VERIFICATION_KEY` (dashboard-exported public key), `PURP_PRIVY_AUTH_ENABLED`, `PRIVY_IDENTITY_MAX_AGE_SECONDS`, and **optional** `PRIVY_APP_SECRET` (REST fallback only). The verification key and app secret must **never** appear in the static frontend bundle.

---

## 4. Primary-wallet state machine

State is per `privy_user_id` (Privy DID).

```
        ┌──────────────┐   exchange w/ linked wallet A, all crypto checks pass
        │   UNBOUND    │ ───────────────────────────────────────────────► insert (DID, primary=A)
        │  (no row)    │                                                   consume nonce
        └──────────────┘                                                   mint session for A → 200
                                                                                 │
                                                                                 ▼
        exchange w/ A (all checks pass) ─────────────────────────────►  ┌──────────────┐
        consume nonce, update last_verified_at, mint session for A →200 │   BOUND(A)   │
                                                                         └──────────────┘
        exchange w/ linked wallet B (B ≠ A, all crypto checks pass):
             consume nonce, NO session, NO binding change,
             audit mismatch → 409 PRIMARY_WALLET_MISMATCH

  Phase-1 terminal rule: NO transition BOUND(A) → BOUND(B).
  Wallet switching is deferred to Phase 2 (explicit, authenticated /auth/privy/switch-primary).
```

**Cross-identity conflict (privacy-preserving).** `primary_wallet_address` is `UNIQUE`. If DID₂ attempts an exchange with a wallet already bound as DID₁'s primary, the binding read/insert conflicts → **the same generic 409 `PRIMARY_WALLET_MISMATCH`** is returned. The client is **never** told whether the wallet is bound to another DID; the detailed reason (`wallet_bound_elsewhere`) lives only in audit metadata. This prevents a second Privy account from obtaining a session for an address that already owns agents/vaults, and prevents enumeration of which wallets belong to other identities.

**Ownership invariant.** A session is only ever minted for the wallet that actually signed and matches the bound primary. Ownership is never silently transferred; existing agents/vaults are never reassigned.

---

## 5. Endpoint contracts

### 5.1 `POST /auth/privy/exchange` (NEW)

**Request**
```
Headers:
  Authorization: Bearer <privy_access_token>
  privy-id-token: <privy_identity_token>
  Content-Type: application/json
Body:
  { "address": "0x…", "nonce": "…", "signature": "0x…" }
```

**Success `200`** (existing `AuthSessionOut` shape)
```json
{ "token": "<opaque Purp session>", "address": "0x…",
  "scopes": ["account:read","account:trade"], "expires_at": "…Z" }
```

**Error responses** — structured `{ "error": <CODE>, "message": <generic> }`:

| HTTP | code | Trigger |
|------|------|---------|
| 400 | `INVALID_REQUEST` | **only:** malformed JSON, invalid/missing body fields or wrong types, or an invalid address **shape** (not 42-char `0x…`) |
| 401 | `AUTHENTICATION_FAILED` | **missing or malformed `Authorization: Bearer` / `privy-id-token` headers**, or any of: access/identity token invalid, expired, wrong `alg`/`iss`/`aud`, stale identity `iat`, DID mismatch, address not an **ethereum linked** wallet, nonce invalid/used/expired, signature invalid, recovered ≠ requested |
| 409 | `PRIMARY_WALLET_MISMATCH` | valid identity but signed wallet ≠ bound primary (**including** wallet bound to another DID — response is identical) |
| 429 | *(existing limiter)* | rate limit — existing behavior preserved |
| 500/503 | `AUTH_SERVICE_UNAVAILABLE` *(retryable)* | unexpected DB failure that prevented the transaction from committing (§6), or — if the optional REST fallback is required — Privy's API is unreachable; local token verification never triggers this |

**Header classification rule.** Missing or malformed Privy token **headers** are an **authentication** failure → `401 AUTHENTICATION_FAILED`, **not** `400`. `400 INVALID_REQUEST` is reserved for malformed JSON, invalid body fields/types, or an invalid address shape. All 401s are **generic**; the specific failed check is recorded only in audit/logs. A **409 retry must request a fresh nonce** (nonce was consumed — see §6). A retryable 500/503 means the nonce was **not** consumed (no commit — see §6).

### 5.2 `POST /auth/logout` (NEW, smallest possible)

No existing user-session revoke endpoint exists (`UserSession.revoked_at` is present but set by nothing today). Add the minimal authenticated endpoint.

**Contract (do not weaken session validation for the sake of repeated 200s):**

- **Auth:** `require_principal` (current Purp bearer) — unchanged validation.
- **Valid current session:** set `revoked_at = now()` on the caller's `UserSession`, write `auth.logout` audit, return `200 { "status": "revoked" }`.
- **Revoked / expired / invalid session:** the **existing `401`** from `require_principal` (a second call after a successful logout therefore returns `401`, not `200` — this is correct, not a bug).
- **DB write failure:** report honestly — never return `200`/`revoked` when the revoke did not commit (§10).

Because the endpoint sits behind `require_principal`, it is **not** idempotently `200`: the frontend must **not** depend on a repeated `200`. Regardless of the server result, the frontend **always** clears local Purp state, calls Privy `logout()`, and clears the selected wallet (§10).

### 5.3 Reused, unchanged

- `POST /auth/nonce`, `GET /auth/me`, `require_principal`, `Principal`, `require_scope`.
- Legacy `POST /auth/verify` — **unchanged**, kept deployed for rollback (see §11).
- All protected routers keep receiving the Purp opaque bearer.

---

## 6. Transaction & race behavior

### Nonce policy (final)

1. **Cryptographically invalid attempts** (bad tokens, bad association, bad signature — steps a–g) follow the **existing failed-verification nonce policy**: the nonce is **not** consumed by a failed verification, matching today's `verify_signature` behavior.
2. **Cryptographically valid attempts** (all of a–g passed) consume the nonce **exactly once**, regardless of binding outcome:
   - **Matching primary:** consume nonce → create session → audit → `200`.
   - **Primary conflict:** consume nonce → create **no** session → change **no** binding → audit mismatch → `409 PRIMARY_WALLET_MISMATCH`.
3. A **409 retry must request a fresh nonce.**

### Transaction (must not self-poison on a business conflict)

A **business** conflict (wallet already bound to a different DID, or DID bound to a different wallet) is a **normal, expected 409** and must **not** abort the outer transaction. A raw `INSERT` that raises `IntegrityError` would poison the transaction and force a rollback — which would contradict the rule that a crypto-valid 409 **consumes the nonce**. Therefore the binding write uses a **non-poisoning** form:

- **Postgres:** `INSERT INTO privy_identities (…) VALUES (…) ON CONFLICT DO NOTHING`, then `SELECT` the row to determine the outcome. (`ON CONFLICT DO NOTHING` covers both the `privy_user_id` PK and the `primary_wallet_address` UNIQUE constraints without raising.)
- **SQLite:** `INSERT … ON CONFLICT DO NOTHING` (SQLite ≥ 3.24) **or** wrap the insert in a **SAVEPOINT / nested transaction** so a constraint violation rolls back only the savepoint, not the outer transaction.

All verification (a–g) happens **before** any DB write. The mutating steps run in **one serialized transaction**:

```
BEGIN
  1. Lock the nonce row (SELECT … FOR UPDATE on Postgres; on SQLite the default
     serialized write transaction / BEGIN IMMEDIATE suffices) and re-check
     used_at IS NULL and not expired.            # closes replay/double-submit
  2. Consume the nonce (used_at = now()).
  3. Binding resolution WITHOUT poisoning the transaction:
       INSERT ON CONFLICT DO NOTHING  (or savepoint-wrapped insert)
       SELECT the row for this DID and for primary_wallet_address = A:
         • our INSERT won            → BOUND(A) just created  → MATCH
         • row exists, DID→primary == A → MATCH  (update last_verified_at)
         • row exists, DID→primary != A → CONFLICT
         • address A already bound to another DID → CONFLICT
  4a. MATCH    → mint UserSession (existing code) + auth.privy.login audit  → COMMIT → 200
  4b. CONFLICT → NO session + NO binding change + auth.privy.primary_mismatch audit
                                                                            → COMMIT → 409
COMMIT
```

- Both `200` **and** `409` reach `COMMIT`, so the crypto-valid nonce consumption in step 2 is durably persisted in **both** cases.
- **Unexpected DB failure** (connection loss, deadlock, unexpected exception) → **full rollback** and a **retryable `500/503 AUTH_SERVICE_UNAVAILABLE`**. In this case the nonce was **not** consumed. **Never report nonce consumption (or a 200/409 outcome) when the transaction could not commit.**

### Concurrent first-login race

Concurrency is resolved by the DB, not by catching exceptions after the fact:

- `privy_user_id` `PRIMARY KEY` + `primary_wallet_address` `UNIQUE` guarantee a single winner.
- The loser's `INSERT ON CONFLICT DO NOTHING` inserts nothing (no raised error, transaction intact); the subsequent `SELECT` reads the now-committed binding and classifies MATCH vs CONFLICT exactly as above.
- Nonce row-locking prevents the same nonce being consumed by two concurrent requests (one wins the lock, the other re-reads `used_at` and fails verification → 401, nonce already used).

---

## 7. Schema & migration

### New table

```
privy_identities
  privy_user_id           TEXT       PRIMARY KEY          -- Privy DID
  primary_wallet_address  TEXT       NOT NULL UNIQUE      -- normalized lowercase 0x…, 42 chars
  created_at              TIMESTAMP  NOT NULL
  updated_at              TIMESTAMP  NOT NULL
  last_verified_at        TIMESTAMP  NOT NULL
```

- **Do NOT persist the full linked-wallet list.** Privy's identity token remains the source of truth; only the single bound primary is stored.
- Addresses are normalized to lowercase before write. Add a **DB-level format check constraint where supported** (Postgres `CHECK (primary_wallet_address ~ '^0x[0-9a-f]{40}$')`); on SQLite rely on application-level `normalize_address` (existing) since older SQLite lacks robust regex checks — document the divergence.
- Indexes: PK on `privy_user_id`, UNIQUE index on `primary_wallet_address` (both created by constraints).

### Migration

- **Additive only.** New Alembic revision creating `privy_identities`. No changes to `owner_address`, `user_sessions`, or `auth_nonces` schemas.
- **Reversible:** downgrade drops `privy_identities`. No data backfill required.
- SQLModel model added in `app/models.py` alongside `UserSession`.

---

## 8. CORS & Privy dashboard configuration

### FastAPI CORS (`app/main.py`)

- **Allowed headers must include:** `authorization`, `content-type`, `privy-id-token`.
- **Exact frontend origins only** — no wildcard. Enumerate production + preview/staging origins explicitly (align with existing `PURP_CORS_ORIGINS` / `PURP_CORS_ORIGIN_REGEX`).
- Keep `allow_credentials=False` (bearer-header model; the exchange does not rely on cookies).

### Privy dashboard rollout checklist

- Production and preview/staging **domain configuration** (allowed origins) set for each environment.
- **OAuth redirect-domain configuration** set where social login providers require it.
- **Identity tokens enabled** for the app (required for `linked_accounts`).
- **Embedded-wallet policy configured** (user-controlled only; no delegated/authorization-key signing).
- **Environment separation:** distinct Privy apps for preview/staging vs. production (distinct `PRIVY_APP_ID` / verification key / optional secret per environment).

---

## 9. Frontend auth state model

- **Single source of truth.** One client auth hook/store owns auth state; it reconciles Privy state and Purp session so the two cannot diverge. It supersedes the direct `window.ethereum` logic in `purp-app/lib/wallet.ts` when Privy is enabled.
- **One Purp local-session key.** Exactly one `localStorage` key holds the Purp opaque token (avoid competing session sources during the legacy/Privy transition).
- **Login-mode exclusivity (two-signal, not app-id inference).** Enablement is driven by an **explicit flag**, never inferred from the app id alone. Privy mode is ON **iff** `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED === "true"` **AND** `NEXT_PUBLIC_PRIVY_APP_ID` is configured (non-empty).
  - Privy mode ON → **Privy login only** (legacy hidden).
  - Privy mode OFF → **legacy wallet login only** (Privy hidden).
  - A failed Privy exchange **never auto-downgrades** to legacy login.
- **Config validation.** Add startup/build-time validation that fails fast on inconsistent config: flag `true` but app id missing/empty, or app id set but flag absent/`false` while Privy UI is referenced. The two signals must agree before Privy mode is served.
- **Wallet eligibility.** Only **ethereum linked** wallets can become the Purp wallet. Connected-but-not-linked → run Privy linking flow → `refreshUser()` + re-fetch identity token → retry. Solana wallets are ineligible for Purp ownership.
- **Frontend order (strict).** `refreshUser()` → fetch fresh access + identity token → `POST /auth/nonce` → `signMessage` → `POST /auth/privy/exchange`.
- **Token retrieval.** Use only documented SDK APIs: `refreshUser()`, `getAccessToken()`, `getIdentityToken()`/`useIdentityToken()`. Do **not** rely on `user.identityToken` unless the installed SDK version documents it.

---

## 10. Sign-out & recovery

### Sign-out (coordinated, order matters)

1. **Attempt Purp session revocation** — call `POST /auth/logout` (§5.2).
2. **Always clear the local Purp token** — regardless of step 1's outcome.
3. **Call Privy `logout()`** — invalidates the Privy refresh token/session client-side (`useLogout`).
4. **Clear selected-wallet state** in the client store.

**Honesty rule:** never report successful server revocation when it failed. If step 1 fails, surface a degraded sign-out state (local token cleared, server session may linger until `exp`) rather than a false success. Because Privy provides no server-side token revocation, the **Purp session is the authoritative revocation point.**

**Disconnect / unlink:** disconnecting or unlinking the active wallet must trigger steps 1–2 immediately, so no **apparently active** Purp session remains.

### Recovery

- Recovery of the login credential (email/social/embedded-wallet recovery) is **Privy's domain**. Purp recovery = re-authenticate and re-exchange; the persisted primary binding returns the user to the **same** Purp identity/ownership.
- **Lost access to the bound primary wallet:** Phase 1 has **no self-serve rebind** (deliberate — prevents silent ownership transfer). Rebinding is an explicit Phase 2 `switch-primary` capability (out of scope here).

---

## 11. Rollout & rollback

### Feature flags

- **Backend `PURP_PRIVY_AUTH_ENABLED`** gates `/auth/privy/exchange`. Legacy `/auth/verify` stays deployed at all times.
- **Frontend** Privy path active **iff** `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED === "true"` **AND** `NEXT_PUBLIC_PRIVY_APP_ID` is configured (enablement is **not** inferred from the app id alone). Login-mode exclusivity + startup/build config validation per §9 (no simultaneous exposure, no auto-downgrade).

### Phases

- **Phase 1 (this design):** Privy login + wallet proof → existing Purp session and address principal. Ship behind flags.
- **Phase 2 (only if needed):** account settings, linked-wallet management, explicit `POST /auth/privy/switch-primary` (authenticated primary-wallet switch, audited).
- **Phase 3 (only on proven demand):** evaluate making the Privy DID the canonical user id and migrating `owner_address` relationships. Out of scope now.

### Rollback

- Flip `PURP_PRIVY_AUTH_ENABLED` off and/or unset `NEXT_PUBLIC_PRIVY_APP_ID` → system reverts to today's SIWE flow with **zero data loss**.
- Full revert additionally drops `privy_identities` (additive migration downgrade).

### Environment / config

- New backend deps: a maintained JWT library (implementation choice PyJWT + `cryptography`, confirmed by the §12 spike).
- New frontend dep: `@privy-io/react-auth`.
- Per-environment Privy apps and env values (§8).

---

## 12. Verification-key spike (pre-implementation gate)

Because Privy's docs are inconsistent about the verification-key type, an implementation spike is a **prerequisite** to finalizing the verification code:

- Export the **real** verification key from the target Privy app's dashboard.
- Prove it **imports** and **verifies a real test token** with the selected maintained Python JWT library, accepting only `alg = ES256` and validating all claims in §3.
- Only after this spike passes may the design label the key type. Until then, the design deliberately does not assert Ed25519 vs P-256.

---

## 13. Threat model

| Threat | Mitigation |
|--------|-----------|
| Forged / tampered Privy token | ES256 signature verify against dashboard key; reject wrong `alg`/`iss`/`aud`/`exp` → 401 |
| `alg` downgrade / `alg=none` | Accept **only** `ES256`; explicit allow-list |
| Token-type confusion (access↔identity) | Verify each independently; require matching `sub`; only identity token yields `linked_accounts` |
| Stale identity token replay | `iat` freshness ≤ `PRIVY_IDENTITY_MAX_AGE_SECONDS` (default 300s) |
| Address spoofing (client claims a wallet it doesn't hold) | EIP-191 recovery must equal requested **and** linked address |
| Connected-but-not-linked wallet | Reject unless present in verified `linked_accounts` (ethereum) |
| Cross-identity ownership grab | `primary_wallet_address` UNIQUE + generic 409; no enumeration leak |
| Nonce replay / double-submit | Single-use nonce + TTL + row-lock in transaction |
| Silent ownership transfer | Session only for signed wallet matching bound primary; no BOUND→BOUND in Phase 1 |
| Privy token leakage | Privy tokens never stored or logged; only Purp session **hash** persisted |
| Secret exposure | Verification key / app secret backend-only; build-output scan asserts absence in bundle |
| Downgrade attack via legacy path | Legacy `/auth/verify` also requires nonce + signature; Privy flag only **adds** checks; no auto-downgrade on failure |
| Privy API outage | Local verification is network-free; only optional REST fallback returns retryable 503 |
| Error-based info leak | Generic 401/409; detailed reasons only in audit metadata |
| Lingering session after logout | `POST /auth/logout` revokes `UserSession`; honest degraded state if revoke fails |

---

## 14. Test matrix

### Unit — token verification (`app/services/privy.py`, new)

| Case | Expect |
|------|--------|
| Valid access + identity token | pass, DID extracted |
| Expired token (`exp` past) | 401 |
| `alg` ≠ ES256 (incl. `none`, RS256) | 401 |
| Wrong `iss` | 401 |
| Wrong `aud` | 401 |
| Missing/altered `sub` | 401 |
| Access DID ≠ identity DID | 401 |
| Identity `iat` older than max age | 401 |
| Tampered signature | 401 |

### Unit — `linked_accounts` & association

| Case | Expect |
|------|--------|
| `linked_accounts` stringified JSON parsed | ethereum wallets extracted |
| Selected address is ethereum linked | pass |
| Selected address only connected (not linked) | 401 |
| Selected address is Solana | rejected (not ownership-eligible) |
| Address casing normalized | match succeeds |

### Unit — nonce, signature, binding state machine

| Case | Expect |
|------|--------|
| Invalid signature | 401, **nonce not consumed** |
| Valid crypto, UNBOUND, wallet A | insert binding, consume nonce, session, 200 |
| Valid crypto, BOUND(A), wallet A | update `last_verified_at`, consume nonce, session, 200 |
| Valid crypto, BOUND(A), wallet B (B linked) | consume nonce, **no session**, 409 |
| Valid crypto, wallet bound to another DID | consume nonce, **no session**, generic 409 (reason in audit only) |
| Nonce reused after 200 | 401 (already used) |
| Nonce reused after 409 | 401 (already used) → client fetches fresh nonce |

### Race & transaction (explicit)

| Case | Expect |
|------|--------|
| Same nonce submitted concurrently (2 requests) | exactly one proceeds; other → 401 (nonce already used) |
| Same DID / same wallet, two separate nonces | both MATCH; single binding; `last_verified_at` updated; two valid sessions |
| Same DID / different wallets | first binds; second → 409, no binding change, **nonce consumed** |
| Different DIDs / same wallet | first binds; second → generic 409 (reason `wallet_bound_elsewhere` in audit only), **nonce consumed** |
| Crypto-valid 409 | transaction **commits**; nonce consumed durably; no session |
| Unexpected DB failure mid-transaction | full rollback; **nonce NOT consumed**; retryable 500/503; no false 200/409 |
| Binding conflict does not poison transaction | `INSERT ON CONFLICT DO NOTHING` / savepoint keeps outer txn alive to commit the 409 |

### Integration — exchange endpoint

| Case | Expect |
|------|--------|
| Full happy path — external linked wallet | 200, valid Purp session |
| Full happy path — embedded wallet | 200, valid Purp session |
| Each 401 trigger end-to-end | generic 401, no session |
| Missing/malformed `Authorization` or `privy-id-token` header | 401 `AUTHENTICATION_FAILED` (not 400) |
| Malformed JSON / bad body types / bad address shape | 400 `INVALID_REQUEST` |
| `POST /auth/logout` with valid session | 200 `revoked`; second call → 401 |
| `POST /auth/logout` when revoke write fails | no false 200; honest error |
| 409 mismatch | generic 409, no binding change, no session |
| Atomic rollback on mid-transaction error | no session, binding unchanged |
| Minted token works with `require_principal` | protected endpoint succeeds |
| Legacy `/auth/verify` unaffected | still works with flag on/off |
| CORS preflight includes `privy-id-token` | allowed |
| Concurrent first-login race (same DID / same address) | exactly one binding, one winner |

### E2E — frontend

| Case | Expect |
|------|--------|
| Email/social login → embedded → exchange | authenticated Purp session |
| External wallet connected-not-linked → link → refresh → exchange | authenticated after linking |
| Sign-out clears all four states | no active-looking Purp session |
| Disconnect/unlink active wallet | immediate Purp sign-out |
| Flag off | legacy login shown; Privy hidden |
| Flag on | Privy login shown; legacy hidden; no auto-downgrade on failure |

### Security regression

| Case | Expect |
|------|--------|
| Replay (nonce, stale identity token) | rejected |
| Token confusion | rejected |
| Spoofed / unlinked address | rejected |
| Secret / verification key in frontend bundle | build-output scan finds none |
| Cross-identity enumeration via error differences | responses indistinguishable |

---

## 15. Open items carried into the implementation plan (not decided here)

- Verification-key spike (§12) must pass before verification code is finalized; key type label is intentionally deferred.
- Exact Python JWT library selection confirmed by the spike (candidate: PyJWT + `cryptography`).
- Precise SQLite vs Postgres check-constraint handling for `primary_wallet_address`.
- Whether `POST /auth/logout` also emits a client-visible degraded-state signal or only a status flag.

*No implementation plan and no application code are part of this document.*
