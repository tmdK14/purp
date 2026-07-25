# Phase 6 WS2 — Admin Controls & Emergency Ops (Design Specification)

- **Date:** 2026-07-25
- **Status:** **Design approved. Ready for WS2 implementation planning.** (Owner amendments 1–8 of 2026-07-25 incorporated. No further design round unless implementation discovery contradicts a decision here.)
- **Depends on:** WS1 frozen (backend `6d8808f`, frontend `3ddf647`). Master design `e0e1d59`.
- **Scope:** local build + verify, no deploy. Nothing pushed/published/deployed/merged/tagged. Paper-only; `restricted_live`/`public_live` stay off and impossible at the DB layer.
- **Evidence categories:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Bounded verification (carried from WS1):** focused tests per task; **one** backend full suite at workstream end; no full suite while a Critical/Important finding is open; one whole-workstream review before freeze.

---

## 1. Goal & boundaries

Deliver a protected admin surface exposing the **14 emergency-ops controls**, each with role-based authorization, mandatory reason, confirmation, idempotency, an audit event, and a safe error response — driven by a typed internal `purp-admin` CLI. **No casual button that silently edits financial records.**

Grounded in a verified inventory of `apps/api/app`: **8 of 14 controls have backing operations; 6 are gaps** needing new endpoints and (for three) new state.

**Out of scope (deferred):** the DB role/permission system (operator/support/finance/security roles); any browser admin page; **reconciliation remediation / compensating entries** (WS2 reconciliation is diagnostics-only, §7).

---

## 2. Admin authorization — three explicit dependencies (Amendment 1)

The existing broad `Principal(is_admin=True)` path (`services/auth.py:98`, minted inside `require_principal` on `X-Admin-Token` at `:104-107`, then checked as `principal.is_admin` by every `admin_router` endpoint) is **ambiguous and must not remain**. WS2 replaces it with three dedicated dependencies.

```text
require_machine_admin      # X-Admin-Token only
require_human_admin        # Authorization: Bearer <admin-session-token> only
require_admin_principal    # accepts either; returns ONE normalized AdminPrincipal
```

### 2.1 Binding rules
- **Human admin:** `Authorization: Bearer <admin-session-token>` (an `AdminSession` token, §2.3).
- **Machine admin:** `X-Admin-Token`.
- **Presenting BOTH credentials is rejected** (400/401, non-revealing) — never silently pick one.
- Admin tokens are **never** passed through `require_principal`.
- **No `UserSession` lookup inside admin authentication.** **No `AdminSession` lookup inside ordinary application authentication.**
- Wrong-token-type failures are **non-revealing** (identical generic denial; never disclose which credential type was expected, nor whether a wallet is allowlisted).
- `require_admin_principal` returns a normalized `AdminPrincipal{principal_type: "human_admin"|"machine_admin", actor_id, wallet_address|None, machine_key_label|None, admin_session_id|None}`.
- **Refactor obligation:** the six existing `admin_router` endpoints (`v1/routes.py:1021` paper-grants, `:1604` fees/settle, `:1640` fee-accruals/reverse, `:1698` jobs/vault-accounting/run, `:1720` accounting/invariants, `:1759` feature-flags) and `require_admin` (`main.py:697`, guarding the `/jobs/*` ops endpoints) migrate onto these dependencies. `require_principal` **stops minting admin principals entirely**. Regression tests must prove each pre-existing admin endpoint still authorizes correctly and that a wallet `UserSession` can never reach any of them.

### 2.2 Human-admin allowlist
- `PURP_ADMIN_ADDRESSES` (comma-separated, normalized). **Validated at startup; fail closed on malformed values.** Default empty ⇒ no wallet admins.
- **Allowlist re-checked on EVERY request**, not only at session creation. Removing an address immediately removes authority, before session expiry.
- Wallet address derived only from the verified `AdminSession`; normalized exact compare.

### 2.3 `AdminSession` — separate model, indexed token lookup
Structural separation (not an audience flag on `UserSession`): a future missed audience check must never turn an ordinary session into an admin-auth path.

**Token format (Amendment 1):**
```text
purp_adm_<prefix>_<secret>
```
- `<prefix>` is stored **indexed** for O(1) lookup; `<secret>` is never stored.
- Stored `token_hash` = **HMAC-SHA-256** using a **dedicated versioned admin-session pepper** (`PURP_ADMIN_SESSION_PEPPER`, `..._PEPPER_VERSION`, previous-peppers map) — mirroring the proven `PepperRegistry` pattern in `v1/credentials.py` (fail-closed when the pepper is absent).
- Lookup = index on `token_prefix`, then **constant-time** hash compare. **Never scan all active sessions comparing hashes.**

**Model `admin_sessions`:** `id`, `token_prefix` (indexed), `token_hash`, `pepper_version`, `wallet_address`, `created_at`, `expires_at`, `revoked_at`, `last_used_at`, `purpose="human_admin_cli"`, `exchange_request_id` (FK → login request), optional bounded client metadata. **No raw token stored.**

**Boundaries:** TTL **10–15 min** (`PURP_ADMIN_SESSION_TTL_MINUTES`, default 15); explicit CLI logout + revoke-all-human-admin-sessions (`revoked_at`); audit records the **session id + wallet address**, never the raw token; machine admin never creates an `AdminSession`.

### 2.4 Audit fields (every admin request)
`principal_type`, wallet address **or** bounded machine-key label (**never the raw `X-Admin-Token`**), `admin_session_id` (human), endpoint, action, target, result, `request_id`, timestamp — via `record_audit_event` (`v1/audit.py:11`; `AuditEvent` at `models.py:500` already carries `actor_type`, `before`, `after`, `request_id`, `outcome`).

### 2.5 Required denial tests
Non-allowlisted wallet; expired `AdminSession`; revoked `AdminSession`; address removed from allowlist mid-session; malformed `PURP_ADMIN_ADDRESSES` (startup fail-closed); ordinary user; **`UserSession` token on an admin route**; **`AdminSession` token on an ordinary app/investor/runtime route**; both credentials presented simultaneously; unknown `token_prefix`; valid prefix + wrong secret.

---

## 3. Loopback login state machine (Amendment 2)

**Reuses the existing browser wallet session — no second signature-verification implementation.**

```text
CLI creates login request
→ browser opens an auth-only bridge route
→ browser authenticates through the existing wallet flow
→ authenticated browser approves the request
→ backend re-checks the admin allowlist
→ backend issues a one-use exchange code
→ browser redirects to the exact loopback URI
→ CLI exchanges code + verifier + state
→ backend creates AdminSession
```

### 3.1 Durable `AdminLoginRequest` model
`request_id`, `pkce_challenge` (**S256**), `pkce_method` (fixed `S256`), `redirect_uri` (exact), `state_hash`, `created_at`, `expires_at`, `approved_at`, `approving_wallet`, `exchange_code_hash`, `exchange_code_expires_at`, `consumed_at`, `status` (`pending|approved|consumed|expired|failed|cancelled`), `failure_reason` (bounded, non-secret).

### 3.2 Requirements (binding)
- **PKCE method is S256** (plain rejected).
- Redirect must be exactly `http://127.0.0.1:<random-port>/<fixed-callback-path>`.
- **Reject** `localhost`, wildcard hosts, non-loopback IPs, fragments, and user-info components.
- Approval, code issuance, and exchange are **bound to the same request, redirect URI, and PKCE challenge**.
- The exchange code is **consumed transactionally** (single-use; concurrent exchange attempts cannot both succeed).
- Exchange-code TTL **~60s**; login-request TTL short (e.g. 5 min).
- **Strict rate limits** on create, approve, and exchange.
- **Generic denial messages** — the endpoints never reveal which wallets are allowlisted.
- The **browser bridge is authentication-only**: it must **never** receive or store the resulting admin bearer token (the token is returned only to the CLI at exchange).

### 3.3 Endpoints
- `POST /auth/admin/login-requests` — CLI creates the request (`redirect_uri`, `state_hash`, `pkce_challenge`).
- Bridge route (browser, authenticated by the **existing** wallet session) — displays the request and `POST .../approve` re-checks the allowlist and issues the one-use exchange code, then redirects to the exact loopback URI.
- `POST /auth/admin/exchange` — CLI submits `{code, code_verifier, state}`; on success mints the `AdminSession` and returns the bearer token **once**.
- `POST /auth/admin/logout`, `POST /auth/admin/logout-all`.

Primitives to build on: `issue_nonce` (`services/auth.py:41`), `verify_signature` (`:58`), session minting (`:76-87`), `AuthNonce` (`models.py:475`), `UserSession` (`:487`), `routes_auth.py:21/27/35/45/53`.

---

## 4. `purp-admin` CLI — location & credential storage (Amendment 3)

**Location (decided): `tools/purp_admin/` — a dedicated internal package in the backend repo.** Not in `purp-agent-kit`, not the public SDK, not a loose one-file script. Generated from / validated against the OpenAPI contract.

**Credential behavior (binding):**
- **OS credential storage is the default persistent mechanism.**
- **No plaintext fallback.** When OS credential storage is unavailable, **persistent login fails closed**.
- An explicit **one-shot, memory-only mode** is provided for keychain-less environments.
- `purp-admin logout` **deletes the local credential AND revokes the server session**.
- **Machine tokens stay environment/CI-provided and are never copied into the human-admin credential store.**

**Command behavior:** `--reason` required (non-empty) on every state-changing command; interactive confirm by default, `--confirm`/`--yes` for non-interactive; auto idempotency key with `--idempotency-key` override; prints target, intended change, environment, and principal **before** confirmation; **refuses production unless an explicit production flag is supplied**; returns `request_id`, `audit_event_id`, and final state; `--json` for CI; **never prints tokens or secrets**; states plainly when an action is **irreversible**.

```bash
purp-admin login
purp-admin agent pause      --agent-id <id> --reason "Market data integrity incident" --confirm
purp-admin agent resume     --agent-id <id> --reason "Incident resolved" --confirm
purp-admin paper-trading    disable --reason "Execution incident" --confirm
purp-admin vault close-only set   --vault-id <id> --reason "Pricing anomaly" --confirm
purp-admin vault close-only clear --vault-id <id> --reason "Anomaly cleared" --confirm
purp-admin market disable   --market-id <id> --reason "Feed corruption" --confirm
purp-admin key revoke-all   --agent-id <id> --reason "Suspected key compromise" --confirm
purp-admin vault nav-recalculate --vault-id <id> --reason "NAV stale after recovery" --confirm
purp-admin reconcile --scope vault --vault-id <id> --checks cash,shares,nav,fees --reason "Investigating mismatch" --confirm
purp-admin logout
```

---

## 5. The 14-control matrix (binding)

Every control: `require_admin_principal` (except where noted), non-empty validated `reason`, explicit `confirm=true`, `Idempotency-Key`, audit event, safe error envelope (`v1/errors.py`), and the atomic sequence of §8. Backing: **E**=exists, **W**=exists but unwired, **G**=gap.

| # | Control | Endpoint (operation id) | CLI | Target | Precondition | Result | Reverse | Reason | Confirm | Idempotency scope | Human | Machine | Audit event | Safe replay |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 (E) | Pause agent | `POST /v1/admin/agents/{id}/pause` (`adminAgentPause`) | `agent pause` | agent (all runtime-capable deployments) | ≥1 active deployment | every current runtime-capable deployment → `paused`, `state_version++` (atomic) | #2 | ✓ | ✓ | (admin,endpoint,agent_id,key) | ✓ | ✓ | `admin.agent.pause` | stored 200 |
| 2 (E) | Resume agent | `POST /v1/admin/agents/{id}/resume` (`adminAgentResume`) | `agent resume` | agent | deployment(s) **manually paused by admin** | only admin-paused deployments → STARTING; readiness/protocol locks respected | #1 | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.agent.resume` | stored 200 |
| 3 (W) | Close vault deposits | `POST /v1/admin/vaults/{id}/deposits/close` (`adminVaultDepositsClose`) | `deposits close` | vault | `deposits_enabled=True` | `Vault.deposits_enabled=False` (`models.py:309`) | #4 | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.deposits_close` | stored 200 |
| 4 (W) | Open vault deposits | `POST /v1/admin/vaults/{id}/deposits/open` (`adminVaultDepositsOpen`) | `deposits open` | vault | `deposits_enabled=False` | `deposits_enabled=True`; response returns **local flag AND effective availability** | #3 | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.deposits_open` | stored 200 |
| 5a (W) | Set vault close-only | `POST /v1/admin/vaults/{id}/close-only/set` (`adminVaultCloseOnlySet`) | `vault close-only set` | vault risk state | manual source not already set | `enter_close_only(reason="manual")` (`risk/state.py:139`) + manual provenance recorded | 5b | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.close_only.set` | stored 200 |
| 5b (W) | Clear vault close-only | `POST /v1/admin/vaults/{id}/close-only/clear` (`adminVaultCloseOnlyClear`) | `vault close-only clear` | vault risk state | manual source set | clears **only** the manual source; higher/other locks persist (§6) | 5a | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.close_only.clear` | stored 200 |
| 6 (E) | Revoke one key | `POST /v1/admin/agents/{id}/keys/{key_id}/revoke` (`adminKeyRevoke`) | `key revoke` | API key | key not revoked | `revoked_at=now` (`credentials.py:481`) | **none (irreversible)** | ✓ | ✓ | (…key_id,key) | ✓ | ✓ | `admin.key.revoke` | stored 200 |
| 7 (G) | Revoke all agent keys | `POST /v1/admin/agents/{id}/keys/revoke-all` (`adminKeyRevokeAll`) | `key revoke-all` | agent | — | all non-revoked keys → `revoked_at=now` (new bulk op) | **none (irreversible)** | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.key.revoke_all` (+count) | stored 200 (count=0) |
| 8a (G) | Disable market | `POST /v1/admin/markets/{id}/disable` (`adminMarketDisable`) | `market disable` | market | `admin_disabled=False` | `markets.admin_disabled=true` + runtime effects (§6) | 8b | ✓ | ✓ | (…market_id,key) | ✓ | ✓ | `admin.market.disable` | stored 200 |
| 8b (G) | Enable market | `POST /v1/admin/markets/{id}/enable` (`adminMarketEnable`) | `market enable` | market | `admin_disabled=True` | clears **only** `admin_disabled`; never forces `is_active=true` (§6) | 8a | ✓ | ✓ | (…market_id,key) | ✓ | ✓ | `admin.market.enable` | stored 200 |
| 9a/9b (E) | Paper trading disable/enable | `POST /v1/admin/flags/paper-trading/{disable\|enable}` | `paper-trading disable\|enable` | global flag | flag in opposite state | global `FeatureFlagOverride` via `set_feature_override` (`feature_flags.py:102`); returns **final effective state** | paired | ✓ | ✓ | (…flag,global,key) | ✓ | ✓ | `admin.flag.paper_trading.{disable\|enable}` | stored 200 |
| 10a/10b (E) | Paper deposits disable/enable | `POST /v1/admin/flags/paper-deposits/{disable\|enable}` | `deposits-global disable\|enable` | global flag | opposite state | same mechanism | paired | ✓ | ✓ | (…flag,global,key) | ✓ | ✓ | `admin.flag.paper_deposits.{disable\|enable}` | stored 200 |
| 11a/11b (E) | Paper withdrawals disable/enable | `POST /v1/admin/flags/paper-withdrawals/{disable\|enable}` | `withdrawals-global disable\|enable` | global flag | opposite state | same mechanism | paired | ✓ | ✓ | (…flag,global,key) | ✓ | ✓ | `admin.flag.paper_withdrawals.{disable\|enable}` | stored 200 |
| 12a/12b (G) | Performance under review mark/clear | `POST /v1/admin/agents/{id}/performance/under-review/{mark\|clear}` | `agent under-review mark\|clear` | agent | opposite state | `performance_under_review_at` set / nulled (§9) | paired | ✓ | ✓ | (…agent_id,key) | ✓ | ✓ | `admin.agent.performance_under_review.{mark\|clear}` | stored 200 |
| 13 (E) | NAV recalculation | `POST /v1/admin/vaults/{id}/nav/recalculate` (`adminVaultNavRecalculate`) | `vault nav-recalculate` | vault | marks available | one authoritative snapshot; trigger `admin_manual_recalculation` | n/a | ✓ | ✓ | (…vault_id,key) | ✓ | ✓ | `admin.vault.nav_recalculate` | stored 200 |
| 14 (G) | Reconciliation diagnostics | `POST /v1/admin/reconciliation/run` (`adminReconciliationRun`) | `reconcile` | scoped target | valid scope+target | **read-only** structured mismatches (§7) | n/a | ✓ | ✓ | (…scope,target,key) | ✓ | ✓ | `admin.reconciliation.run` | stored 200 |

**Generic flag endpoint restriction (Amendment 4):** the pre-existing `PUT /v1/admin/feature-flags` (`v1/routes.py:1759`) is restricted to **`require_machine_admin` only** during WS2, so it cannot bypass the dedicated control surface; the dedicated per-flag endpoints accept **both** admin types. Each direction of every paired control has its own operation id, CLI command, audit event, preconditions, idempotency behavior, and focused tests.

---

## 6. Operational effect of each control (Amendment 5)

- **Pause agent:** atomically pauses **every current runtime-capable deployment** belonging to the agent (not one selected deployment). All-or-nothing in one transaction.
- **Resume agent:** resumes **only deployments that were manually (admin) paused**; **never bypasses** readiness, protocol-compatibility, or other locks. Deployments paused for other reasons stay paused.
- **Vault close-only:** clearing the **manual** source must **not** clear a disconnect, invariant, loss-limit, drawdown, or other higher-priority lock. Given `_REASON_PRECEDENCE` (`risk/state.py:61`: `paused<daily_loss<disconnected<manual<drawdown`) stores a single reason, clearing manual must **re-evaluate remaining active sources** and keep the vault close-only under the correct surviving reason — never a blanket clear.
- **Market disable:** rejects **new open/increase** intents; **cancels non-terminal exposure-increasing paper orders**; continues allowing **safe reduce/close** operations.
- **Market enable:** clears **only** `admin_disabled`; does **not** force `is_active=true` when market data is stale/unhealthy (the stale-market job `services/queries.py:293` remains authoritative for `is_active`, and must **never** auto-clear `admin_disabled`).
- **Performance under review:** publicly **labels** the data and **excludes it from ranking/leaderboard** calculations, while **preserving historical records** (no deletion, no recomputation of history).
- **Vault deposits open:** response returns **both** local `deposits_enabled` **and** effective availability; opening one vault **must not bypass** a global deposits-disabled flag.

---

## 7. Reconciliation is read-only diagnostics (Amendment 6)

The existing paths are **mutating** — `record_reconciliation` (`services/reconciliation.py:76`) can engage `AgentTradingAccount.kill_switch` (`:98-101`) and writes `PositionReconciliation`; `reconcile_due_accounts` (`:167`) drives it. Those **cannot** be the same operation as an admin diagnostic.

**Binding for WS2:**
- `POST /v1/admin/reconciliation/run` is **read-only diagnostics**.
- It must **not** change a kill switch, positions, ledger rows, reconciliation state, or accounting state.
- **Extract or add pure diagnostic functions** where the existing jobs mutate (compute-only; no writes).
- Returns **structured mismatches with stable codes** only.
- **Any compensating remediation is a separate future endpoint — not part of WS2.**
- *Clarification:* "read-only" is with respect to domain/accounting state. The **audit event and idempotency record are the only writes** this endpoint performs (required by §8).

**Discriminated request schema:** a Pydantic discriminated union on `scope` — `vault|agent|market|accounting-period|global`. Every non-global scope has its **required** target field (`vault_id`, `agent_id`, `market_id`, `period_key`). A **missing target fails validation (422)** and must **never widen to global**; `global` is only reachable when explicitly requested. `checks[]` is a bounded enum (`cash, positions, orders_fills, shares, vault_total_shares, nav, paper_balances, fees, runtime_state`). Optional `dry_run` defaults true and cannot be set false in WS2 (no remediation exists).

---

## 8. Atomic idempotency / mutation / audit (Amendment 7)

Every control follows exactly this order, committing **once**:

1. Authenticate and authorize (`require_admin_principal`).
2. Validate reason, confirmation, target, and expected state.
3. Claim idempotency using a **canonical request hash** (`v1/idempotency.py` `canonical_request_hash:59`, `claim_idempotency:179`).
4. **Lock the target** (`with_for_update`, as `lifecycle.py:535` already does).
5. Apply the mutation.
6. Write the audit event (`record_audit_event`).
7. Complete the idempotency record (`complete_idempotency:248`).
8. **Commit once.**

**Binding behavior:**
- Same key + same canonical request ⇒ returns the **stored result**.
- Same key + different reason, target, or action ⇒ **`IDEMPOTENCY_CONFLICT`**.
- **No `session.rollback()` may destroy an outer transaction** (use savepoints/nested transactions if partial recovery is needed).
- **Audit failure must prevent the control mutation from committing** (audit and mutation share the single transaction).
- Stored replay responses are **bounded and secret-free**.
- **Reason validation:** trimmed length **8–500 characters**; **rejects control characters**; stored in the audit event (private) and **never echoed in public responses**.

---

## 9. Migration inventory (Amendment 8)

WS2 requires reversible migrations for:

1. **`admin_sessions`** — §2.3, incl. **index on `token_prefix`** and expiry index.
2. **Durable admin login/exchange requests** (`admin_login_requests`) — §3.1, incl. **uniqueness/indexes guaranteeing single-use exchange** (unique `exchange_code_hash`; index on `expires_at`/`exchange_code_expires_at`).
3. **`markets.admin_disabled`** — boolean, default false, distinct from `is_active`.
4. **Agent performance-review state** — **`performance_under_review_at` (nullable timestamp)**, preferred over a bare boolean. Public responses expose **status + timestamp**; the **private incident reason lives only in the audit event**.
5. **Manual close-only provenance** — fields identifying that the manual source was set, and by whom/when, so §6's source-aware clearing and attribution are possible.
6. Any additional indexes/uniqueness constraints the above require.

**Every migration needs:** fresh-upgrade tests; **upgrade-from-current-head** tests; **ORM/Alembic drift checks**; supported **downgrade** tests; **PostgreSQL DDL rendering** (SQLite is the local engine — render/compile PG DDL as a check, per the existing `postgresql` dialect pattern in `tests/test_v2_runtime_auth.py`); and **exact uniqueness + expiry-index verification**.

Migrations stay under orchestrator control (per project policy) and are authored as a coherent set, not ad hoc per task.

---

## 10. Acceptance criteria (WS2)

1. All 14 controls (with every paired reverse action) implemented per §5, matched by focused tests.
2. Three admin dependencies per §2; `require_principal` no longer mints admin principals; all six pre-existing admin endpoints + `/jobs/*` migrated with regression tests.
3. All §2.5 denial tests pass, including both wrong-token-type directions and dual-credential rejection.
4. Loopback login honors every §3 requirement (S256, exact loopback redirect, rejected redirect variants, transactional single-use code, rate limits, generic denials, bridge never sees the admin token).
5. CLI at `tools/purp_admin/` with OS-keychain-default, no-plaintext-fallback, fail-closed, one-shot memory mode, logout revoking server-side.
6. Operational effects per §6 verified by tests (esp. source-aware close-only clearing, market-disable order handling, under-review ranking exclusion, deposits global precedence).
7. Reconciliation endpoint proven **non-mutating** (§7) with a test asserting no domain/accounting state changed.
8. Atomic sequence per §8, incl. `IDEMPOTENCY_CONFLICT` on divergent same-key requests and audit-failure-blocks-commit.
9. All §9 migrations with their full test matrix.
10. No admin control reachable by a runtime credential (extends WS1's forbidden-capability matrix).
11. One backend full suite at workstream end; zero Critical/Important open before it; one whole-workstream review before freeze.

## 11. UNVERIFIED / deferred

- Cross-platform **OS-keychain** behavior beyond the primary dev OS — **UNVERIFIED**, documented.
- Full **live browser wallet round-trip** for `purp-admin login` — exercised locally where possible; residual live path may carry to WS7/alpha, **DOCUMENTED** where not executed.
- **PostgreSQL runtime** migration execution — PG **DDL rendering** is checked locally; execution against a real PG server remains **UNVERIFIED** (CI).
- DB role/permission system, browser admin page, reconciliation **remediation** — **deferred**.
