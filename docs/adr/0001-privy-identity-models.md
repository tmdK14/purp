# ADR-0001: Privy identity model reconciliation (`privy_identities` vs `privy_auth_identities` vs `agent_privy_wallets`)

- **Status:** Proposed
- **Date:** 2026-08-03
- **Scope:** Plan 6A integration (Stack 0 records the decision; the identity
  migration itself is a later, independently reviewed stack).

## Context

Two branches model Privy authentication identity differently, and a third table
models a distinct concept (agent custody wallets):

- `main` (`4726f66`) uses **`privy_identities`** (class `PrivyIdentity`,
  `apps/api/app/models.py`), written/read by
  `apps/api/app/services/privy_exchange.py`.
- Plan 6A (`live-trading/plan-6a`, HEAD `efee776`) introduced
  **`privy_auth_identities`** (class `PrivyAuthIdentity`,
  `apps/api/app/models.py`), written/read by the Plan 6A
  `apps/api/app/services/privy_exchange.py`.
- Plan 6A also introduced **`agent_privy_wallets`** (class `AgentPrivyWallet`,
  `apps/api/app/v1/models.py`, migration `live12_privy_wallets`) — a **separate
  custody table** for agent execution wallets, **not** an authentication
  identity table.

### Divergent Alembic lineage

Both branches share the common revision **`ws2admin0001`**
(`20260725_1200_phase6_ws2_admin_controls.py`). From there the graphs diverge:

- `main` head: **`privy0001`** (`20260729_1200_privy_identities.py`,
  `down_revision = "ws2admin0001"`) — creates `privy_identities`.
- Plan 6A head: **`live14privyauth01`**
  (`20260803_0003_live14_privy_auth_identities.py`) — the tip of a linear
  `live01…live14` chain rooted at `ws2admin0001` — creates
  `privy_auth_identities` (via `live14`) and `agent_privy_wallets` (via
  `live12privywallet01`).

When these branches integrate, a **merge revision** joins the two graph heads so
Alembic has a single head. That merge reconciles the *migration graph* only; it
does **not** reconcile *identity semantics* — after the merge both
`privy_identities` and `privy_auth_identities` tables would exist and there would
be two candidate authentication stores. Semantic reconciliation is a separate
decision, which this ADR addresses.

## Model comparison

| Aspect | `privy_identities` (main) | `privy_auth_identities` (Plan 6A) | `agent_privy_wallets` (Plan 6A) |
|---|---|---|---|
| Purpose | Bind one Privy DID to one primary EVM wallet (hybrid login) | Same authentication binding, **environment-scoped** | Agent execution/custody wallet binding |
| Owning subsystem | Auth (`app/services/privy_exchange.py`) | Auth (`app/services/privy_exchange.py`) | Agent custody (`app/v1`, Plan 6 Privy custody) |
| Environment scoping | **None** (no `environment` column) | **Yes** — `environment` column, indexed | **Yes** — `environment IN ('testnet','mainnet')` (CHECK) |
| Identity key | PK = `privy_user_id` (the DID) | Surrogate PK `id`; logical key = `(environment, privy_user_id)` | Surrogate PK `id`; resolved by `(agent_id, environment)` |
| Wallet semantics | `primary_wallet_address` = the user's login wallet | `primary_wallet_address` = the user's login wallet | `wallet_address` + `privy_wallet_id` = agent's custody/execution wallet |
| Uniqueness constraints | `primary_wallet_address` UNIQUE; DID unique via PK | `UNIQUE(environment, privy_user_id)` and `UNIQUE(environment, primary_wallet_address)` | Partial-unique index: one `ACTIVE` binding per `(agent_id, environment)` |
| Disabled/revoked behavior | None (no lifecycle disable column) | `disabled_at` nullable timestamp | `status IN ('ACTIVE','DISABLED')` + `disabled_at` |
| Current readers/writers | `privy_exchange.py` on `main` (upsert on conflict-do-nothing; lookup by DID and by wallet) | `privy_exchange.py` on Plan 6A (env-scoped upsert; also stores optional `privy_session_id`) | Agent custody/execution paths in `app/v1` |
| Custody vs authentication | **Authentication** | **Authentication** | **Custody/execution** (must never be conflated with auth identity) |
| Production data expected | **Yes** — production backend (app.purp.win) is expected to hold rows | Staging currently has **1 row**; no production rows yet | Per-agent operational data; not an auth store |

Additional fields of note:

- `PrivyAuthIdentity` carries `privy_session_id` and `disabled_at` that
  `PrivyIdentity` lacks; it explicitly stores **no** tokens, signatures, OTPs,
  Privy secrets, or private keys — only the DID, normalized primary wallet,
  optional session id, and lifecycle timestamps.
- `AgentPrivyWallet` carries `agent_id`, `user_id`, `privy_wallet_id`,
  `policy_id`, `authorization_model`
  (`application-controlled` | `user-delegated`), and `chain_type`. Its model
  docstring explicitly states it is a **DISTINCT concept** from login identities
  and must be resolved by `(agent_id, environment)`, never by address alone.

**Key point:** `agent_privy_wallets` is custody, not authentication. It is
included here only to prevent conflation; the reconciliation decision below is
strictly between the two *authentication* tables.

## Integration choices

### Choice A — Retain `privy_identities` as canonical (adapt Plan 6A exchange to it)

- **Data mapping:** Drop `privy_auth_identities`; adapt the Plan 6A
  `privy_exchange.py` to write/read `privy_identities`. The Plan 6A staging row
  maps back to `(privy_user_id, primary_wallet_address)` with the
  `environment`, `privy_session_id`, and `disabled_at` fields discarded.
- **Conflict policy:** Existing `main` conflict-do-nothing semantics
  (DID-as-PK, wallet-unique) are kept.
- **Environment assignment:** N/A — model has no environment concept; all rows
  share one namespace.
- **Rollback behavior:** Simple — revert Plan 6A's `live14` migration; `main`'s
  `privy0001` remains authoritative.
- **Dual-write requirements:** None.
- **Security risks:** Loses environment scoping — a testnet/staging login
  binding and a production login binding share one uniqueness namespace, so a
  wallet or DID cannot be independently bound per environment. Loss of
  `disabled_at` removes an identity-revocation lever.
- **Operational complexity:** Low to integrate, but regresses the Plan 6A
  environment-scoped design and forces re-porting of the Plan 6A exchange logic.

### Choice B — Migrate to `privy_auth_identities` (backfill main rows, deprecate old table)

- **Data mapping:** Backfill every existing `privy_identities` row into
  `privy_auth_identities` as `(environment="production", privy_user_id,
  primary_wallet_address)` with `privy_session_id = NULL`, `disabled_at = NULL`,
  and timestamps copied. Deprecate then drop `privy_identities` after backfill
  verification.
- **Conflict policy:** New env-scoped unique constraints
  (`(environment, privy_user_id)`, `(environment, primary_wallet_address)`)
  govern; production backfill rows cannot collide with the existing staging row
  because their `environment` differs (`production` vs staging env).
- **Environment assignment for existing rows:** existing `main` rows →
  `environment = "production"`.
- **Rollback behavior:** Reversible if the backfill migration is written with a
  reconstructable down-path (production rows re-projected to `privy_identities`
  by stripping the environment); requires validating no non-production rows or
  `disabled_at` values would be lost on downgrade.
- **Dual-write requirements:** A brief transitional dual-write (or a
  read-through shim) may be needed only if old and new code run concurrently
  during rollout; the end state is single-write to `privy_auth_identities`.
- **Security risks:** Low in the steady state — a single canonical, env-scoped
  auth store. The main risk is confined to the one-time backfill (correct
  environment tagging, address normalization, uniqueness collisions), which is
  verifiable.
- **Operational complexity:** Moderate — one data-backfill migration plus
  verification — but it matches the model the Plan 6A code already uses.

### Choice C — Retain both tables permanently (separate purposes)

- **Data mapping:** No migration; `main` code keeps writing `privy_identities`,
  Plan 6A code keeps writing `privy_auth_identities`.
- **Conflict policy:** Two independent uniqueness regimes that do not know about
  each other.
- **Environment assignment:** Only `privy_auth_identities` is env-scoped;
  `privy_identities` remains global.
- **Rollback behavior:** Nothing to roll back, but nothing is reconciled.
- **Dual-write requirements:** To keep the two consistent, the exchange path
  would have to **dual-write both tables** indefinitely.
- **Security risks:** **High** — two actively written authentication identity
  stores create authentication ambiguity: a DID/wallet could be bound, disabled,
  or rebound in one store but not the other, so which table is authoritative for
  a login decision becomes undefined. This is an authentication-integrity/security
  hazard.
- **Operational complexity:** High and permanent — every future auth change must
  touch and reconcile both tables.

## Recommendation

**Adopt Choice B — migrate to `privy_auth_identities` as the single canonical
authentication identity store**, backfilling existing `main` rows with
`environment = "production"`. Rationale:

- It is the model the Plan 6A code already uses (the Plan 6A `privy_exchange.py`
  reads/writes `PrivyAuthIdentity`).
- It is environment-scoped and future-proof (testnet/staging/production
  isolation, plus `privy_session_id` and `disabled_at` lifecycle support).
- It yields a single authoritative auth store, avoiding the ambiguity of two
  competing tables.

This ADR **explicitly rejects Choice C as a permanent end-state**: two
authentication identity tables both actively written would create authentication
ambiguity and a corresponding security risk, and must not be the steady state. A
short transitional dual-write during migration is acceptable only as a rollout
mechanism toward the single canonical store, never as the final architecture.

**Not implemented in Stack 0.** The final identity migration (schema
deprecation, the `environment="production"` data backfill, and its verification)
is **not** implemented here. It must be its own reviewed stack that includes:

1. A backfill migration mapping `privy_identities` → `privy_auth_identities`
   with `environment="production"`.
2. Explicit verification (row-count parity, address normalization, uniqueness,
   and no orphaned/duplicate bindings) before dropping `privy_identities`.
3. A defined, tested rollback path.

`agent_privy_wallets` is out of scope for this reconciliation and remains a
distinct custody table; it must never be merged into or treated as an
authentication identity store.

## Consequences

- Plan 6A's `privy_auth_identities` becomes the canonical authentication
  identity table once the (separate) migration stack lands and verifies the
  backfill; `privy_identities` is deprecated and then dropped.
- Existing production authentication rows are preserved under
  `environment="production"`; environment isolation and identity revocation
  (`disabled_at`) become first-class.
- Until the migration stack lands, `main` continues to use `privy_identities`
  unchanged; Stack 0 records this decision only and makes no schema change.
- The one-time backfill is the concentrated risk and must be gated by explicit
  verification and a rollback path.
- A permanent dual authentication store is prohibited by this ADR.


---

## Validated code references (Stack 0 audit)

Verified against `origin/main` (4726f66) and `live-trading/plan-6a` (efee776).

### `privy_identities` (main) — AUTHENTICATION
- Model: `apps/api/app/models.py:503-518` (PK `privy_user_id`:514; unique `primary_wallet_address`:515; `created/updated/last_verified_at`:516-518). No `environment`, no `disabled_at`.
- Migration: `apps/api/alembic/versions/20260729_1200_privy_identities.py` (`uq_privy_identities_primary_wallet_address`; PG CHECK `^0x[0-9a-f]{40}$`).
- Endpoint: `POST /auth/privy/exchange` (`routes_auth.py:95`; service call `:64`).
- Writers: `services/privy_exchange.py` `_insert_binding_non_poisoning` `:89/:93/:99`; MATCH-branch timestamp update `~:190-194`.
- Readers: get by DID `:161`; select by wallet `:163`. Only reader/writer is the exchange service.

### `privy_auth_identities` (plan-6a) — AUTHENTICATION, environment-scoped
- Model: `apps/api/app/models.py:531-568` (surrogate `id`:559; `environment`:561; `privy_user_id`:562; `primary_wallet_address`:563; `privy_session_id`:564; timestamps 565-567; `disabled_at`:568). Unique `(env,did)` + `(env,wallet)` `:549-555`.
- Migration: `20260803_0003_live14_privy_auth_identities.py` (both uniques; PG CHECK).
- Endpoint: `POST /auth/privy/exchange` (`routes_auth.py:139`; service call `:67`).
- Writers: `_insert_binding_non_poisoning` `:125/:129/:135`; MATCH update `:291-296` (sets `privy_session_id`).
- Readers: `_binding_for_did` `:140-146`; `_binding_for_wallet` `:149-155`. Disabled check -> `auth_failed`.

### `agent_privy_wallets` (plan-6a) — CUSTODY, not authentication
- Model: `apps/api/app/v1/models.py:175-218` (per-agent execution wallets; `environment` in {testnet,mainnet}; `status`; `policy_id`).
- Only reader: `resolve_agent_privy_wallet`, `apps/api/app/signer/privy/signer.py:45-61`. No non-test writers.
- Distinct namespace: environment domain {testnet,mainnet} vs auth {development,staging,production}. Never conflate with auth identity.

### Production-data likelihood
main's `POST /auth/privy/exchange` writes `privy_identities` and is merged into main (HEAD 4726f66 = merge of feat/privy-auth-backend). Production runs main, so production likely holds real `privy_identities` rows and zero `privy_auth_identities` rows (inferred from code + deploy topology; not a live DB read).

### Proposed field mapping — `privy_identities` -> `privy_auth_identities` (Choice B; NOT implemented here)
| Target (PrivyAuthIdentity) | Source (PrivyIdentity) | Rule |
|---|---|---|
| `id` | (none) | generated surrogate PK |
| `environment` | (none) | constant `"production"` for existing main rows |
| `privy_user_id` | `privy_user_id` | carry over |
| `primary_wallet_address` | `primary_wallet_address` | carry over (already lowercase-normalized on both sides) |
| `privy_session_id` | (none) | NULL |
| `created_at` / `updated_at` / `last_verified_at` | same | carry over |
| `disabled_at` | (none) | NULL |

Uniqueness: main enforces global unique (PK DID, unique wallet); assigning all rows `environment="production"` preserves per-environment uniqueness with no expected collision. Backfill conflict policy: on `(environment,privy_user_id)` or `(environment,primary_wallet_address)` conflict, reconcile under review (never silently rebind). This backfill is a separate reviewed stack and is **not implemented in Stack 0**.


---

## Stack 1 — final decision & implementation (this stack)

**Status: Accepted (Stack 1).** `privy_auth_identities` is the **canonical**
authentication-identity store; `privy_identities` is **transitional legacy**
retained only for rollback; `agent_privy_wallets` is separate **custody** and out
of scope. **No permanent dual authentication store is permitted.**

### Final canonical schema (`privy_auth_identities`)
`id` (surrogate PK), `environment`, `privy_user_id`, `primary_wallet_address`
(normalized lowercase), `privy_session_id` (nullable), `created_at`,
`updated_at`, `last_verified_at`, `disabled_at` (nullable). Constraints: unique
`(environment, privy_user_id)`, unique `(environment, primary_wallet_address)`,
`environment IN (development,staging,production)`, non-empty DID + wallet, and a
PostgreSQL `~ '^0x[0-9a-f]{40}$'` wallet-format CHECK. No token/signature/secret
columns. Model: `apps/api/app/models.py` `PrivyAuthIdentity`.

### Migration graph (real, non-analytical)
Grafted **linearly onto main's `privy0001` head** (not the Stack 0 analytical
merge): `privy0001 -> s1identcanon01 -> s1identbackfill01` (head). Fresh install
and `main@privy0001` upgrade both converge to the single head
`s1identbackfill01`, additively.

### Final field mapping (backfill `s1identbackfill01`)
`privy_user_id` -> `privy_user_id`; `lower(primary_wallet_address)` ->
`primary_wallet_address`; `environment` := `'production'` for existing legacy
rows; `privy_session_id`/`disabled_at` := NULL (no legacy equivalent);
`created_at`/`updated_at`/`last_verified_at` carried over. Set-based, idempotent
(authoritative NOT EXISTS), safe for an empty legacy table.

### Conflict policy (fail-safe, sanitized)
The backfill **aborts and rolls back** (never silently picks a row), emitting
only a **count + category** (no DIDs/addresses), on: malformed legacy wallet;
mixed-case/normalized wallet collision in legacy; or a pre-existing canonical row
that conflicts with a legacy binding (same env+DID -> different wallet, or same
env+wallet -> different DID). Environment-scoped unique constraints guarantee
exactly one concurrent same-`(environment, privy_user_id)` insert succeeds.

### Rollback behavior
`downgrade s1identbackfill01` deletes only the backfilled `environment=production`
canonical rows (Stack 1 switches no runtime writers, so no app has written
canonical production rows); `downgrade s1identcanon01` drops the canonical table.
The legacy `privy_identities` table and its data are **retained** throughout.

### Legacy-table deprecation plan
`privy_identities` is marked transitional legacy (model docstring). It is NOT
dropped in Stack 1. New writes to it stop in the authentication-runtime stack
(when readers/writers switch to `privy_auth_identities`); it is removed only in a
separately reviewed future migration after a rollback window.

### Where runtime readers/writers switch
Not in Stack 1. The authentication-runtime stack repoints
`app/services/privy_exchange.py` + `routes_auth.py` from `PrivyIdentity` to
`PrivyAuthIdentity` (main's `/auth/privy/exchange` today writes `privy_identities`).

### Production operational checklist (for the runtime stack)
1. Apply Stack 1 migrations (canonical table + backfill) — verify
   `privy_identities` count == `privy_auth_identities` (environment=production).
2. Confirm the backfill did not abort (no conflict counts in migration logs).
3. Only then deploy the auth-runtime cutover that writes/reads the canonical
   table. 4. Retain `privy_identities` for the agreed rollback window before its
   removal migration.

### Scope note
Stack 1 grafts ONLY the identity table + backfill onto `privy0001`; it does NOT
graft the full Plan 6A structural schema (~50 `live_*` tables), which would
require porting trading models (prohibited in Stack 1). The frozen
`alembic/migration_support.py` + import-isolation test are provided so the later
schema stack can bring the `live01-11` migrations self-contained.


### Self-containment scope — completed vs deferred (Stack 1)
**Completed in Stack 1:** the migration-safety *mechanism* — a frozen
`alembic/migration_support.py` (state-name constants + a migration-safe
`PreciseNumeric`, with tests asserting the historical values) and an
**import-isolation test** that fails if ANY Alembic revision imports `app.*`/
runtime code (only `migration_support` is sanctioned). Stack 1's own revisions
are import-clean.
**Deferred (NOT done here):** Stack 1 does **not** contain or modify the Plan 6A
revisions `live01`–`live11`; those files are absent from this branch. It does
**not** claim they are remediated. Importing them into the future
structural-schema integration branch is **blocked** until their runtime imports
(`app.trading.domain.states`, `app.v1.models.PreciseNumeric`, and 6 dead
`app.v1.models` imports) are replaced with `migration_support` — the exact edits
are in `docs/integration/plan6a-migration-import-blockers.md`. Stack 1 is not
broadened into the trading-schema stack.


### Online vs offline migration (validation is NOT identical)
The backfill's conflict **preflight is data-dependent** and runs **only when the
migration executes against a live database** (online). `alembic upgrade --sql`
(offline) **cannot** inspect rows, so it emits the idempotent backfill INSERT for
**review only** and performs **no** malformed/duplicate/normalized-collision/
canonical-conflict detection. Therefore:
- **Production execution MUST use the online migration path** — unsafe identity
  conflicts are detected and rolled back only when the migration runs against the
  database.
- Offline SQL is a review artifact; it uses the same canonical `'production'`
  literal and contains no identity values or secrets, but must not be treated as
  validated.
