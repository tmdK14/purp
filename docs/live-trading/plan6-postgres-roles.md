# Plan 6A.1 — PostgreSQL Role Matrix + Pooling Recommendation

**Status:** design proposal `[proposed]`, grounded in the existing
`services/signer/db_roles.sql`. No database is provisioned; no role is applied. PostgreSQL 16
is fixed (Decision 8); host/region unselected (`plan6-postgres-host-comparison.md`). Principle:
**deny-by-default** — a role receives only the grants it demonstrably needs; every table not
explicitly granted is inaccessible (no `PUBLIC` grants, no ambient `roles/owner`).

## 0. Grounding in the shipped roles

`services/signer/db_roles.sql` already defines two least-privilege service roles:

- `purp_signer_ro_rw` (`NOLOGIN`) — `SELECT` on verification inputs (`live_agents`,
  `risk_mandate_versions`, `effective_risk_authorizations`, `agent_versions`,
  `live_signer_policies`, `live_wrapped_credentials`, `live_agent_workflow_locks`,
  `live_reconciliation_incidents`, `live_venue_orders`, `live_signing_domain_verifications`);
  `INSERT` only on `live_signing_requests`, `live_signer_decisions`, `live_risk_evaluations`,
  `live_credential_lifecycle_events`. **No** grant on user/strategy/mandate/balance/order/
  fill/fee tables → denied by default.
- `purp_emergency_ro_rw` (`NOLOGIN`) — `SELECT` on policy/reconciliation/venue-order/snapshot
  tables; `INSERT` on its own operational tables; **column-scoped** `UPDATE` on exactly
  `live_halt_incidents(resolved, resolved_at)`, `live_revocation_records(status,
  venue_confirmed, user_action_required, updated_at)`, and `live_signer_policies(status,
  disabled_at)`.

This document **extends** that pattern with the migration, application, and read-only
operational roles required by charter §10, without changing the two shipped roles.

## 1. Role matrix (`[proposed]`)

Roles are `NOLOGIN` group roles; each environment (testnet / mainnet) has **separate** login
users `GRANT`ed the appropriate group role (charter §8 isolation; `plan3-gcp-deployment.md`
§4). Login users carry credentials; group roles carry privileges.

| Role | Purpose | DDL? | DML scope | Notable denials |
|---|---|---|---|---|
| `purp_migrate` | Schema owner / migrations (Alembic from head `live11walletbind01`) | **Yes** (CREATE/ALTER/DROP, own schema) | Full on owned objects **only during migration** | Not used by any running service; **no runtime login**; separated from app role |
| `purp_app_rw` | Consumer API + worker (`apps/api`) runtime | **No** | `SELECT/INSERT/UPDATE/DELETE` on **application** tables per least-priv | **No DDL**; no access to signer credential tables (`live_wrapped_credentials`), no `USAGE` on migration-only objects |
| `purp_signer_ro_rw` *(shipped)* | Isolated signer | No | `SELECT` verification inputs; `INSERT` signer tables | No user/strategy/mandate/balance/order/fill/fee access |
| `purp_emergency_ro_rw` *(shipped)* | Emergency controller | No | `SELECT` policy/recon/venue; `INSERT` own tables; **column-scoped** `UPDATE` | Same broad denials as signer |
| `purp_readonly_ops` | Operational read-only (dashboards, on-call inspection, charter §17 observability) | No | `SELECT` on an **explicit non-sensitive allowlist** of tables/views | **No** `SELECT` on `live_wrapped_credentials`, screening/eligibility evidence, or any secret-bearing column; no write anywhere |

### 1.1 Deny-by-default enforcement (all roles)

- Revoke ambient access at bootstrap: `REVOKE ALL ON DATABASE <db> FROM PUBLIC;`
  `REVOKE ALL ON SCHEMA public FROM PUBLIC;` `REVOKE CREATE ON SCHEMA public FROM PUBLIC;`
- Grant `USAGE` on schema per role, then **only** the enumerated table/column privileges.
- No role is granted `roles/owner`-equivalent superuser; `purp_migrate` owns objects but is
  **not** a login role used at runtime (charter §9's deny `roles/owner` principle mirrored at
  the DB layer).
- Prefer **column-level** grants for any mutable-status pattern (as `db_roles.sql` already does
  for the emergency controller) so a compromised service cannot rewrite arbitrary columns.
- `default_transaction_read_only = on` where a role is conceptually read-only
  (`purp_readonly_ops`, and the read paths of the signer/controller) as defence-in-depth.

### 1.2 Application role boundary (`purp_app_rw`)

`purp_app_rw` must **not** be able to:

- Read `live_wrapped_credentials` or any VSK/DEK/KEK-bearing column (custody isolation —
  `plan6-signer-custody-threat-model.md`). The application never unwraps a credential.
- Perform DDL (schema drift must go through `purp_migrate` + Alembic single head).
- Write to signer/emergency append-only audit tables (those are the services' own tables).

Its exact table allowlist is derived from the Alembic model at provisioning time and pinned in
the `postgres` Terraform module `[proposed]`; it is **not** enumerated as `ALL TABLES` — each
application table is granted explicitly so a new sensitive table is denied until reviewed.

## 2. Pooling recommendation (evidence-based)

Two levels, addressing different failure modes:

### 2.1 Application-side pool (SQLAlchemy) — required, not sufficient

`apps/api` already uses SQLAlchemy engine pooling. Keep a **bounded** pool per process with
`pool_pre_ping=True` and a `pool_recycle` below the host's idle-timeout, sized so
`(processes × pool_size)` stays under the host's `max_connections` ceiling
(`plan6-postgres-host-comparison.md` — ceiling is tier/plan-dependent, **TBV**). Cite
"SQLAlchemy documentation → Connection Pooling". This protects a single service but **does not**
bound total connections across many replicas.

### 2.2 PgBouncer (transaction pooling) — recommended once replica count grows

**Recommendation:** front the database with **PgBouncer in `transaction` pooling mode** when
the number of app/worker/signer/controller instances makes `(instances × app_pool)` approach
the host connection ceiling — which is the expected state once the signer + controller +
API + worker all connect, especially on lower-tier hosts. Evidence/reasoning:

- Managed hosts cap `max_connections` by tier (`plan6-postgres-host-comparison.md`); the signer
  and controller each hold their own least-priv connections in addition to the API/worker pool.
  Transaction pooling multiplexes many client connections onto few server connections, keeping
  the server side well under the cap. Cite "PgBouncer documentation → pool_mode".
- **Caveat (must be honoured):** `transaction` mode disables session-level features
  (server-side prepared statements without protocol-level support, `SET`/session state,
  advisory-lock-across-statements, `LISTEN/NOTIFY`). Verify the app + Alembic usage is
  transaction-pooling-safe before enabling; if a component needs session features, give it a
  **separate** `session`-mode pool or a direct connection. Cite "PgBouncer → Feature matrix
  for pool modes".
- If the selected host provides a **built-in** pooler (e.g. AlloyDB connection management, or a
  managed PgBouncer), prefer it over a self-run PgBouncer to reduce the shared-failure-domain
  surface (charter §12).
- **Do not** route the migration role (`purp_migrate`) through a transaction pooler — run
  migrations on a **direct** connection so DDL and session state behave correctly.

### 2.3 Decision inputs still needed

Pool sizing and the PgBouncer threshold depend on the host's measured `max_connections`, the
final replica counts per service, and whether the host offers a built-in pooler — all
**TBV/TBM** until the host (`plan6-postgres-host-comparison.md`) and region
(`plan6-region-evidence.md`) are chosen. No numeric pool sizes are fixed here.

## 3. Verification (deferred to the PostgreSQL lane)

Role grants + deny-by-default must be verified on **managed PostgreSQL 16** (never sqlite) via
the existing CI lane (`.github/workflows/contracts.yml`;
`apps/api/app/tests/postgres_release_gate.py`) plus a role-permission test asserting the
negative cases (e.g. `purp_app_rw` cannot `SELECT live_wrapped_credentials`; `purp_signer_ro_rw`
cannot touch user/order/fee tables; `purp_readonly_ops` cannot write). Authoring that test is a
straightforward follow-up; execution needs the PostgreSQL lane (deferred per
`plan6a1-execution-manifest.md`). This document changes **no** existing role.

## 4. Open decisions requiring human approval (`BLOCKED_REQUIRED`)

- **Final `purp_app_rw` table allowlist** (derived from the Alembic model) — Owner: **Ops
  owner + Security owner**.
- **PgBouncer vs host built-in pooler**, and the pooling threshold — Owner: **Ops owner**,
  after host selection.
- **Whether `purp_readonly_ops` is granted at all in production** vs on-demand break-glass —
  Owner: **Security owner**.
- **IAM DB auth vs password** for each login user (recommend IAM where the host supports it,
  `plan6-postgres-host-comparison.md`) — Owner: **Security owner**.

**Citations to verify in review:** `services/signer/db_roles.sql` (in-repo, authoritative for
the two shipped roles), "PostgreSQL 16 documentation → GRANT / Database Roles / Privileges",
"PgBouncer documentation", "SQLAlchemy documentation → Connection Pooling", and the selected
host's IAM-auth + connection-limit docs (`plan6-postgres-host-comparison.md`). No pool size and
no host is fixed here.
