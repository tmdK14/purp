# Phase 6 WS2 — Admin Controls & Emergency Ops (Design Specification)

- **Date:** 2026-07-25
- **Status:** Design — owner design decisions incorporated (2026-07-25, §9). Awaiting final owner sign-off on this spec before the WS2 implementation plan is written.
- **Depends on:** WS1 frozen (backend `6d8808f`, frontend `3ddf647`). Master design `e0e1d59`.
- **Scope:** local build + verify, no deploy. Nothing pushed/published/deployed/merged/tagged. Paper-only; `restricted_live`/`public_live` stay off and impossible at the DB layer.
- **Evidence categories:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.

---

## 1. Goal & boundaries

Deliver a protected admin surface exposing the **14 emergency-ops controls** from the Phase 6 prompt, each with role-based authorization, mandatory reason, confirmation, idempotency, an audit event, and a safe error response — driven by a typed internal `purp-admin` CLI. **No casual button that silently edits financial records.**

This spec is grounded in an inventory of the existing backend (`apps/api/app`). **8 of 14 controls already have backing operations; 6 are gaps** requiring new endpoints (and, for two, new state).

**Out of scope (deferred):** the DB role/permission system (operator/support/finance/security roles) and any browser admin page — both explicitly deferred by the master design.

---

## 2. Admin authorization model (D1 — two principal types)

Today `is_admin` is granted **only** by a matching `X-Admin-Token` (`services/auth.py:98-107`); no wallet address is ever admin, and `UserSession` has no audience/role field. WS2 adds a **second, audience-scoped** admin principal for humans, without a role table.

### 2.1 Machine admin (unchanged surface, hardened auditing)
- `X-Admin-Token` → `Principal(is_admin=True, principal_type="machine_admin")`.
- Constant-time compare (already done in WS1). **The raw token is never written to audit logs** — audit records a *bounded machine principal identifier* (e.g. `machine_admin` + a configured key label), never the secret.
- Used by CI, smoke tests, and emergency automation.

### 2.2 Human admin (new — separate AdminSession, short-lived)
- New config `PURP_ADMIN_ADDRESSES` (comma-separated, normalized). **Validated at startup; fail closed on malformed values.** Default empty ⇒ no wallet admins.
- A human admin obtains a **short-lived admin bearer token** (backed by a dedicated `AdminSession`, §2.3) only via the loopback-nonce login (§3). Presented on an admin endpoint, it yields `Principal(is_admin=True, principal_type="human_admin", address=<allowlisted wallet>)`.
- **Strict separation (binding):** a normal `UserSession` token must **never** authenticate an admin endpoint; an `AdminSession` token must **never** authenticate ordinary app/investor/runtime/wallet-session endpoints. Admin auth uses a **dedicated `require_human_admin` dependency** (distinct from `require_principal`/`require_wallet_principal`).
- **Allowlist re-checked on EVERY request** — not only at session creation. Removing a wallet from `PURP_ADMIN_ADDRESSES` (or restarting with it removed) immediately revokes that session's authority, even before expiry.
- Wallet address derived only from the verified session; normalized exact compare.

### 2.3 Token model — separate `AdminSession` (owner decision 2026-07-25)
Structural separation is chosen over an audience flag on `UserSession`: a future missed audience check must never be able to turn an ordinary wallet session into an admin-auth path. Flow:

```text
wallet authentication → allowlist check → one-time CLI exchange code → short-lived AdminSession → admin-only bearer token
```

**`AdminSession` model (new table + reversible migration):** `id`, `token_hash` (hash only — **no raw token stored**), `wallet_address`, `created_at`, `expires_at`, `revoked_at`, `last_used_at`, `purpose="human_admin_cli"`, `exchange_request_id`, optional bounded client/machine metadata.

**Boundaries (binding):**
- Short-lived: **10–15 min** TTL (`PURP_ADMIN_SESSION_TTL_MINUTES`, default 15).
- Exchange codes expire within **~60s**, single-use, bound to the CLI request (state/PKCE).
- Explicit CLI **logout** and **revoke-all-human-admin-sessions** (set `revoked_at`).
- Store only a hash of the token; validate via `hmac`/constant-time hash compare.
- Audit the **session id** and **wallet address**, never the raw token.
- Machine administration stays entirely on the separate `X-Admin-Token` path — no `AdminSession` involved.

### 2.4 Audit fields (every admin request)
`principal_type` (human_admin | machine_admin), wallet address **or** bounded machine-key identifier, endpoint, action, target, result, `request_id`, timestamp — via `record_audit_event` (`v1/audit.py:11`, which already carries `actor_type`, `before`, `after`, `request_id`, `outcome`).

### 2.5 Required denial tests (D1)
Non-allowlisted wallet; expired admin session; malformed `PURP_ADMIN_ADDRESSES` (startup fail-closed); ordinary user; an `audience="app"` token on an admin route; an `audience="admin"` token on a normal runtime route.

---

## 3. Human-admin CLI authentication — loopback-nonce (D2, owner-specified)

```text
purp-admin login
→ CLI opens a local loopback listener on 127.0.0.1 (random port, random state)
→ browser opens the existing wallet-auth flow
→ backend issues a one-time, purpose-bound login challenge (admin audience)
→ wallet signs through its normal provider (EIP-191, as today)
→ backend verifies the wallet signature AND the admin allowlist
→ browser returns a one-time exchange code to the loopback callback (bound to state)
→ CLI exchanges the code for a short-lived admin-scoped token
```

**Binding boundaries (verbatim from owner):**
- The CLI **never** handles wallet private keys or seed phrases.
- The loopback callback binds to **`127.0.0.1`**, not all interfaces.
- The callback **port and state are random**.
- The **exchange code is single-use, short-lived, and bound to the CLI request** (state/PKCE-style binding).
- Admin tokens are **audience-scoped** and cannot authenticate normal runtime operations.
- Human-admin tokens **expire quickly** and support explicit logout/revocation.
- Persistent storage uses **OS credential storage only**; otherwise **memory-only**. Never plaintext on disk, never in shell history.
- Machine automation remains on **`X-Admin-Token`**.
- The **raw machine token is never written to audit logs**.
- Production commands require an **explicit production flag and confirmation**.

**New backend surface for the flow (indicative; plan finalizes):**
- `POST /auth/admin/challenge` — mint a one-time admin-login challenge bound to a CLI-supplied `state` (and PKCE `code_challenge`); short TTL.
- Reuse `POST /auth/verify`-style EIP-191 signature verification, but gated on `address ∈ PURP_ADMIN_ADDRESSES`, then issue a **one-time exchange code** (single-use, **~60s TTL**, bound to `state`/`exchange_request_id`) to the loopback callback.
- `POST /auth/admin/exchange` — CLI exchanges `{code, code_verifier, state}` for the short-lived admin bearer token, which mints the **`AdminSession`** (§2.3). Single-use; the code cannot be replayed.
- `POST /auth/admin/logout` and `POST /auth/admin/logout-all` — revoke the current / all human-admin sessions (set `revoked_at`).

The wallet-auth primitives to build on: `issue_nonce` (`services/auth.py:41`), `verify_signature` (`:58`), session minting (`:76-87`), `AuthNonce`/`UserSession` models.

---

## 4. The 14-control matrix (binding — built before the implementation plan)

Columns: **Control · Endpoint · CLI · Target · Precondition · Result state · Reversible · Reason required · Confirm field · Idempotency scope · Human-admin · Machine-admin · Audit event · Safe-replay response.** All endpoints under `/v1/admin`; all require `is_admin`; all require a non-empty `reason` and explicit `confirm=true` (CLI: `--reason` + `--confirm`); all carry an `Idempotency-Key` (CLI auto-generates, `--idempotency-key` override) resolved via the existing `IdempotencyRecord` table (`v1/idempotency.py` `claim_idempotency`/`complete_idempotency`); all emit an audit event; all return the project's safe error envelope (`errors.py`), never leaking internals.

Backing status: **E**=exists, **W**=function/field exists but unwired, **G**=gap (new state/endpoint).

| # | Control | Endpoint | CLI | Target | Precondition | Result | Rev? | Reason | Confirm | Idempotency scope | Human | Machine | Audit event | Safe replay |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 (E) | Pause one agent | `POST /v1/admin/agents/{id}/pause` | `purp-admin agent pause` | agent/deployment | deployment RUNNING/STARTING | `AgentDeployment.status=paused`, `state_version++` | yes | ✓ | ✓ | (admin,endpoint,agent_id,key) | ✓ | ✓ | `admin.agent.pause` | replay returns stored 200 (already paused) |
| 2 (E) | Resume one agent | `POST /v1/admin/agents/{id}/resume` | `agent resume` | agent/deployment | PAUSED | status→STARTING | yes | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.agent.resume` | stored 200 |
| 3 (W) | Close paper deposits (vault) | `POST /v1/admin/vaults/{id}/deposits/close` | `vault deposits-close` | vault | `deposits_enabled=True` | `Vault.deposits_enabled=False` | yes | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.deposits_close` | stored 200 (already closed) |
| 4 (W) | Open paper deposits (vault) | `POST /v1/admin/vaults/{id}/deposits/open` | `vault deposits-open` | vault | `deposits_enabled=False` | `deposits_enabled=True` | yes | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.deposits_open` | stored 200 |
| 5 (W) | Set vault close-only | `POST /v1/admin/vaults/{id}/close-only` | `vault close-only` | vault risk state | not already manual close-only | `VaultRiskState.close_only=True, reason=manual` (`enter_close_only` `risk/state.py:139`) | yes (manual reset via `clear_close_only`) | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.close_only` | stored 200 (idempotent enter) |
| 6 (E) | Revoke one key | `POST /v1/admin/agents/{id}/keys/{key_id}/revoke` | `key revoke` | agent API key | key not revoked | `AgentApiKey.revoked_at=now` (`credentials.py:481`) | **no** | ✓ | ✓ | (…key_id,key) | ✓ | ✓ | `admin.key.revoke` | stored 200 (already revoked) |
| 7 (G) | Revoke all agent keys | `POST /v1/admin/agents/{id}/keys/revoke-all` | `key revoke-all` | agent | agent has ≥0 active keys | all non-revoked `AgentApiKey.revoked_at=now` (new bulk op) | **no** | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.key.revoke_all` (metadata: count) | stored 200 (count=0 on replay) |
| 8 (G) | Disable one market | `POST /v1/admin/markets/{id}/disable` | `market disable` | market | `is_active=True` | `Market.is_active=False` + **sticky admin-disable flag** so the stale-market job can't silently re-enable | yes (`enable`) | ✓ | ✓ | (…market_id,key) | ✓ | ✓ | `admin.market.disable` | stored 200 |
| 9 (E) | Disable paper trading (global) | `POST /v1/admin/flags/paper-trading/disable` | `flag disable paper-trading` | global flag | flag enabled | global `FeatureFlagOverride(paper_trading_enabled=False)` (`set_feature_override` `feature_flags.py:102`) | yes | ✓ | ✓ | (…flag,global) | ✓ | ✓ | `admin.flag.paper_trading.disable` | stored 200 |
| 10 (E) | Disable paper deposits (global) | `POST /v1/admin/flags/paper-deposits/disable` | `flag disable paper-deposits` | global flag | enabled | global override `paper_deposits_enabled=False` | yes | ✓ | ✓ | (…flag,global) | ✓ | ✓ | `admin.flag.paper_deposits.disable` | stored 200 |
| 11 (E) | Disable paper withdrawals (global) | `POST /v1/admin/flags/paper-withdrawals/disable` | `flag disable paper-withdrawals` | global flag | enabled | global override `paper_withdrawals_enabled=False` | yes | ✓ | ✓ | (…flag,global) | ✓ | ✓ | `admin.flag.paper_withdrawals.disable` | stored 200 |
| 12 (G) | Mark performance data under review | `POST /v1/admin/agents/{id}/performance/under-review` | `agent mark-under-review` | agent | not under review | **new** `StrategyAgent.performance_under_review=True` (+ migration; surfaced read-only in public projection) | yes (`clear`) | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.agent.performance_under_review` | stored 200 |
| 13 (E*) | Trigger NAV recalculation | `POST /v1/admin/vaults/{id}/nav/recalculate` | `vault nav-recalc` | vault | vault priced/active | `compute_nav`+`record_snapshot` for that vault (`nav.py:109/229`) — an **action**, not a toggle | n/a (recompute) | ✓ | ✓ | (…vault_id,run-key) | ✓ | ✓ | `admin.vault.nav_recalculate` | stored 200 (same run-key → cached result) |
| 14 (E*) | Trigger reconciliation | `POST /v1/admin/reconciliation/run` | `reconciliation run` | account/execution scope | — | `reconcile_due_accounts` (`reconciliation.py:167`) and/or `sync_open_execution_intents_once` (`execution_reconciliation.py:13`) — **action**, may set `kill_switch`/`PositionReconciliation` | n/a | ✓ | ✓ | (…scope,run-key) | ✓ | ✓ | `admin.reconciliation.run` | stored 200 (cached run) |

Notes:
- **Reversible=no** controls (6, 7) must state that plainly in the CLI confirmation preview.
- **Controls 9–11 get paired `disable` AND `enable` endpoints** (owner decision): `POST /v1/admin/flags/{paper-trading|paper-deposits|paper-withdrawals}/{disable|enable}`. Each is a thin wrapper over the existing `set_feature_override` (`feature_flags.py:102`) — **no duplicated flag state machinery**. Each request requires non-empty reason, explicit confirm, idempotency key, and (where useful) an *expected current state / revision*; the response returns the **final effective flag state**. Precise audit events `admin.flag.paper_trading.disable` / `.enable`, etc. The generic `PUT /v1/admin/feature-flags` stays for internal compatibility (candidate to restrict to machine-admin later) but is **not** the operator interface.
- **Control 13 (NAV recalc) — targeted, owner-specified:** `POST /v1/admin/vaults/{vault_id}/nav/recalculate` must lock/serialize work for that vault; recompute **one** authoritative NAV snapshot with fresh marks and the existing Phase 4 accounting logic; **refuse when required marks are unavailable**; **never alter historical ledger entries**; record trigger `admin_manual_recalculation`; return previous state, new state, snapshot id, request id, audit-event id; idempotent per (vault, idempotency key). Wraps `compute_nav`/`record_snapshot` — no duplicated accounting logic.
- **Control 14 (reconciliation) — scoped diagnostics, owner-specified:** `POST /v1/admin/reconciliation/run` takes an explicit **scope object** — `scope ∈ {vault, agent, market, accounting-period, global}`, a target id, and a bounded `checks[]` (cash, positions, orders_fills, shares, nav, fees, …). **`global` only when explicitly requested — an omitted target never silently becomes global.** **Defaults to diagnostics (dry-run), not automatic repair;** returns structured mismatches with stable codes; **never "fixes" by deleting or editing ledger history** — any remediation is a *separate explicit compensating action*. Audit records scope, checks, mismatch count, duration, result. Wraps `reconcile_due_accounts`/`sync_open_execution_intents_once` — no duplicated logic.
- **New state/migrations required:** control 12 (`StrategyAgent.performance_under_review` + reversible migration), control 8 (explicit `admin_disabled` marker distinct from `is_active`, so `deactivate_stale_markets`/collector can't auto-re-enable an admin-disabled market), controls 3/4 (a setter path for `Vault.deposits_enabled`, which currently has no writer), and the `AdminSession` table (§2.3).

---

## 5. Cross-cutting requirements (every control)

- **Role-based authz:** `is_admin` (human or machine) — else 403 (safe, non-revealing).
- **Mandatory reason:** non-empty `reason`; stored in the audit event.
- **Confirmation:** explicit `confirm=true` in the request body; CLI prints target + intended change + environment + principal, then requires `--confirm` (non-interactive) or interactive `y/N`.
- **Idempotency:** `IdempotencyRecord` (`claim_idempotency`/`complete_idempotency`) keyed on `(principal_type, principal_id, endpoint, idempotency_key)`; safe replay returns the stored response, never a double-apply.
- **Audit event:** `record_audit_event` with `principal_type`, target, `before`/`after`, `request_id`, `outcome`.
- **Safe error response:** the project error envelope (`errors.py`); no stack traces, no internal detail, no secret echo.
- **Idempotency for actions (13/14):** a repeated key returns the prior run result.

## 6. `purp-admin` CLI (internal ops tooling)

- Location: internal (e.g. `purp/scripts` or a dedicated internal package) — **not** the public `@purp/cli` developers install. Plan finalizes.
- Generated from / validated against the OpenAPI contract.
- Auth: human flow via `purp-admin login` (§3); machine flow via `X-Admin-Token` env/CI.
- Every state-changing command: `--reason` (required, non-empty), interactive confirm by default, `--confirm`/`--yes` for non-interactive, auto `--idempotency-key` (override allowed).
- Prints target, intended change, current environment, and principal **before** confirmation.
- **Refuses production unless an explicit `--environment production` (or equivalent) flag is supplied.**
- Returns `request_id`, `audit_event_id`, and final state; `--json` for CI.
- Never prints tokens or secrets.

Representative commands (explicit, no raw flag names):
```bash
purp-admin login
purp-admin agent pause --agent-id <id> --reason "Market data integrity incident" --confirm
purp-admin paper-trading disable --reason "Execution incident" --confirm
purp-admin deposits close --vault-id <id> --reason "Accounting reconciliation" --confirm
purp-admin withdrawals close --reason "NAV unavailable" --confirm
purp-admin key revoke-all --agent-id <id> --reason "Suspected key compromise" --confirm
purp-admin vault nav-recalculate --vault-id <id> --reason "NAV stale after market recovery" --confirm
purp-admin reconcile --scope vault --vault-id <id> --checks cash,shares,nav,fees --reason "Investigating mismatch" --confirm
purp-admin logout
```

## 7. Acceptance criteria (WS2)

1. All 14 controls implemented with role-based authz, mandatory reason, confirmation, idempotency, audit event, safe error — matched by tests.
2. The 14-row control matrix is realized exactly (this §4 table), with tests per control.
3. D1 denial tests pass (non-allowlisted wallet, expired admin session, malformed config, ordinary user, wrong-audience token both directions).
4. Loopback-nonce login honors every §3 boundary; the CLI never handles private keys/seed phrases; admin token audience-scoped, short-lived, revocable.
5. New migrations (controls 8/12, deposits setter) are reversible and covered.
6. Emergency-controls tests pass; no control can be invoked by a runtime credential (extends WS1's forbidden-capability matrix).
7. One backend full suite at workstream end (bounded policy); zero Critical/Important open before it.

## 8. UNVERIFIED / deferred

- Real OS-keychain integration behavior across platforms — **UNVERIFIED** locally beyond the primary dev OS; documented.
- Live browser wallet round-trip for `purp-admin login` — exercised locally where possible; full live path may carry to WS7/alpha. **DOCUMENTED** where not executed.
- DB role/permission system and browser admin page — **deferred** (out of scope, master design).

---

## 9. Resolved design decisions (owner, 2026-07-25)

1. **Token model:** **separate `AdminSession` model** (§2.3), not an audience flag on `UserSession`. Dedicated `require_human_admin`; allowlist re-checked every request; hash-only storage.
2. **Control 8 stickiness:** **yes** — explicit `admin_disabled` marker distinct from `is_active`; the stale-market job must not auto-re-enable an admin-disabled market.
3. **Controls 9–11 surface:** **dedicated per-flag `disable`/`enable` endpoints** wrapping `set_feature_override`; generic `PUT /v1/admin/feature-flags` retained for internal compatibility only.
4. **NAV/reconciliation scope:** **targeted per-vault NAV recalc + scoped reconciliation** (`vault|agent|market|accounting-period|global`, `global` only when explicit); diagnostics/dry-run default; never alter ledger history; wrap existing services.
5. **Admin session TTL:** **10–15 min** (default 15); `purp-admin login` re-authenticates (no silent long-lived refresh); explicit logout + revoke-all supported.

All five resolved — no open questions remain for the implementation plan.
