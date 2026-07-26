# Phase 6 · WS4 — Reconciliation & Recovery (Design Specification)

- **Status:** DRAFT for owner review (self-approved under delegated autonomy
  2026-07-26 to proceed into the implementation plan).
- **Base heads:** backend code `aa010f9` (docs `e09dba7`), frontend `5eb7925`,
  agent-kit `64e1703`.
- **Scope stance:** local build + verify, no deploy. No push / npm publish /
  deploy / merge / tag. No live or real-money execution; `restricted_live` /
  `public_live` remain off and impossible at the DB layer. Evidence-category
  discipline (IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED /
  UNVERIFIED) is binding, and a SQLite-only exercise can never be reported as
  PostgreSQL restore verification.

---

## 0. Purpose

WS4 makes Purp *operationally recoverable and provably consistent* without
adding any new financial mutation. It delivers:

1. Operator **reconciliation commands and diagnostics** that detect and
   explain discrepancies (building on the WS2 read-only diagnostics).
2. **Recovery procedures** (runbooks) for reasoning about and responding to a
   detected discrepancy.
3. **Database backup and restore tooling** (PostgreSQL logical backups).
4. **Restore verification** into an isolated database.
5. A machine-readable **ledger/accounting integrity suite**.
6. **Operational runbooks**.
7. **Evidence classification** for every claim.

WS4 adds **no** trading features, **no** automatic financial repair, **no**
production infrastructure, and **no** deployment changes.

---

## 1. What already exists (grounding; do not re-invent)

| Concern | Location | Notes |
|---|---|---|
| Read-only diagnostics | `apps/api/app/v1/reconciliation_diagnostics.py` | 9 checks → `Mismatch(code, check, vault_id, message, details)`; pure SELECTs; discriminated request schema; `dry_run` forced `True`. |
| Admin control 14 endpoint | `apps/api/app/v1/admin_routes.py` (`/v1/admin/reconciliation/run`) | Only writes are the shared audit event + idempotency record via `admin_controls.execute_admin_control`. |
| Invariant helpers (pure) | `apps/api/app/v1/vaults/invariants.py`, `apps/api/app/v1/accounting.py` (`assert_invariants`), `apps/api/app/v1/orders.py` (`_fill_totals`) | Reused by the diagnostics module. |
| Migration doctor | `apps/api/app/database.py` — `diagnose_migration_state()`, `migrate()`, `_repair_stamped_but_ahead()`, `_alembic_config()` | Detects partial/pending revisions, head, `alembic_version`; reused for restore verification. |
| Internal CLI | `tools/purp_admin/__main__.py` (`build_parser()`, argparse subparsers, `set_defaults(handler=…)`), `commands/`, `client.py`, `credentials.py` (keychain), `loopback.py`/`pkce.py` (login) | Keychain-only; loopback-nonce login. New WS4 groups attach here. |
| Env / DB config | `apps/api/app/config.py` — `Settings.environment ∈ {development, staging, production}` (validated), `Settings.database_url` (sqlite default, `postgres://`→`postgresql://`, Railway `DATABASE_URL` adoption) | `database.py::_is_sqlite` branches engine args. |
| Postgres release gate | `apps/api/app/tests/postgres_release_gate.py` | Existing PG-targeted gate harness. |
| docker-compose | `docker-compose.yml` (repo root) | Candidate local PostgreSQL source for LOCALLY EXECUTED evidence. |

### Authoritative accounting records (the domain WS4 reconciles)

| Record | Model / table | Role in hierarchy |
|---|---|---|
| Immutable accounting ledger | `PaperBalanceEntry` / `paper_balance_entries`; vault cash ledger via `VaultTransaction` settlement | **Authoritative** — never edited to match a derived view. |
| Confirmed paper transactions | `VaultTransaction` / `vault_transactions` | Authoritative for deposits/withdrawals. |
| Share ledger & balances | `VaultAccount.share_balance` / `vault_accounts`; `Vault.total_shares` | Derived-from-ledger; reconciled, not rewritten. |
| Positions & fills | `Position` / `positions`, `Order`/`Fill` | Reconciled against each other. |
| Derived NAV snapshots | `NavSnapshot` / `nav_snapshots` | **Rebuildable** — recompute, never edit ledger to match. |
| Cached / public projections | `VaultMarketplaceMetrics`, cached order totals | Fully rebuildable. |
| Fee / HWM state | `FeeAccrual` / `fee_accruals` | Internally-consistent invariant target. |
| Idempotency | `IdempotencyRecord` / `idempotency_records` | Partial-completion detector target. |
| Audit | `AuditEvent` / `audit_events` | Compensating-action evidence target. |
| Emergency flags | `FeatureFlagOverride` / `feature_flag_overrides` | Live-execution-disabled target. |

---

## 2. Design decision 1 — Reconciliation stays diagnostic-first (BINDING)

The WS2 endpoint and `reconciliation_diagnostics.py` remain **read-only** for
domain and accounting state. WS4 operator commands may:

- Detect discrepancies, produce structured reports, explain expected vs actual,
  identify the affected vault/account/agent/period, and **recommend** a
  compensating action.

WS4 must **never** silently: rewrite ledger history, delete fills/transactions,
change historical NAV snapshots, change share balances, clear kill switches, or
modify investor balances.

**Remediation is OUT OF SCOPE for WS4 implementation.** WS4 defines the
*contract* a future compensating operation must satisfy but ships **zero**
repair writers. The contract (documented, not coded, unless a specific safe
action is later approved):

> A compensating operation is a **separately named** command (never a flag on a
> diagnostic), requires an explicit `--confirm` + `--reason`, writes its own
> `IdempotencyRecord` and `AuditEvent` atomically with the change, targets a
> named authoritative record, and never edits the immutable ledger to match a
> derived projection (only rebuilds derived projections forward).

The only "repair" WS4 will *permit itself to design as safe* is **rebuild of a
derived projection** (e.g. recompute a NAV snapshot, re-derive a cached order
total) — and even those are **not implemented in WS4**; they are listed as the
first candidates for a future, separately-approved compensating command.

---

## 3. Design decision 2 — Authoritative-record hierarchy (BINDING)

```text
Immutable accounting ledger
→ confirmed paper transactions
→ share ledger and balances
→ positions and fills
→ derived NAV snapshots
→ cached/public projections
```

When two records disagree, the higher record wins and the lower is treated as
needing rebuild. NAV snapshots and marketplace projections are derived and may
be rebuilt; ledger history is never edited to match a derived view. Every
integrity finding names which side is authoritative in its `recommended_action`.

---

## 4. Design decision 3 — Backup strategy (PostgreSQL logical)

Portable baseline = `pg_dump` / `pg_restore`. Separate procedures:

- **Full** database backup (`pg_dump -Fc`, custom format).
- **Schema-only** (`pg_dump --schema-only`).
- **Data-only** (`pg_dump --data-only`) where useful.
- **Restore into an empty verification database**.
- **Backup metadata + checksums** (sidecar `*.meta.json` + `*.sha256`).
- **Retention guidance** (documented; no scheduler shipped).
- **Restore validation** (Section 5).

No provider snapshots / PITR / cross-region replication are claimed — none are
configured. Backup files MUST:

- Never be committed to Git (add `*.dump`, `*.sql.gz`, `backups/` to
  `.gitignore`; backup dir lives outside the repo tree by default, e.g.
  `PURP_BACKUP_DIR`).
- Never include application `.env` files.
- Be treated as sensitive.
- Carry a SHA-256 checksum.
- Record in metadata: database server version, Alembic head/schema revision,
  creation time (UTC), and source environment (`development`/`staging`/
  `production`).
- Never print DB credentials in commands or logs (credentials sourced from
  `PGPASSWORD`/`~/.pgpass`/`DATABASE_URL` env, never argv; logs redact the URL
  to host/db only).

---

## 5. Design decision 4 — Restore model (BINDING flow)

Restoration targets a **new or explicitly empty** database by default. The
runbook and the command **refuse or strongly guard** restoring over an active
DB (require `--target-db` distinct from the live URL, require the target to be
empty or `--force-empty` with typed confirmation; refuse if target
`environment` resolves to `production` without an explicit production ack).

Required flow (each step gates the next):

```text
validate backup metadata + checksum
→ create isolated restore target
→ restore schema + data
→ run Alembic head verification            (reuse diagnose_migration_state)
→ run ORM/schema drift checks
→ run accounting integrity diagnostics     (Section 6 suite)
→ run application read-only smoke checks
→ produce a restore report
```

No production cutover is part of local WS4.

---

## 6. Design decision 5 — Recovery integrity suite (machine-readable)

A new service, `apps/api/app/v1/recovery/integrity.py`, wraps the existing
read-only diagnostics **plus** the additional checks below and emits a
structured, machine-readable report. It performs **only** SELECTs.

### 6.1 Finding schema (every mismatch)

```text
code                stable string (e.g. LEDGER_UNBALANCED)
severity            critical | high | medium | low | info
scope               global | vault | agent | market | accounting-period
target              { kind, id }  e.g. {"kind":"vault","id":12}
expected            string
actual              string
recommended_action  string (names the authoritative record)
```

The existing `Mismatch` fields (`code`, `check`, `vault_id`, `message`,
`details`) are mapped into this schema via a **severity/scope catalog** (a
single source-of-truth table keyed by `code`). Reused diagnostics keep their
codes; new checks add new codes. Redaction rule below is binding.

### 6.2 Required checks

Reused from `reconciliation_diagnostics.py` (already implemented):

- Ledger/cash: `CASH_LEDGER_MISMATCH`.
- Paper USDC vs ledger: `PAPER_BALANCE_LEDGER_MISMATCH`, `PAPER_BALANCE_NEGATIVE`.
- Positions valid + positions↔fills: `POSITION_INVARIANT_VIOLATION`,
  `ORDER_FILLED_QUANTITY_MISMATCH`, `ORDER_FEES_MISMATCH`.
- Shares: `SHARE_BALANCE_NEGATIVE`, `VAULT_TOTAL_SHARES_MISMATCH`.
- NAV components: `NAV_COMPONENTS_MISMATCH`.
- Fees/HWM: `FEE_SPLIT_MISMATCH`, `FEE_SETTLEMENT_PRICE_DRIFT`.
- Runtime coherence: `RISK_STATE_INCOHERENT`.

New WS4 checks (read-only additions):

- **Ledger entries balance by accounting rules** — `LEDGER_UNBALANCED`
  (re-derive each vault's cash from `VaultTransaction`/settlement and confirm
  the ledger sum reconciles; extend the existing cash check into an explicit
  balance assertion where the accounting rules define paired entries).
- **NAV recomputable without changing historical ledger rows** —
  `NAV_RECOMPUTE_DIVERGES` (recompute NAV in-memory from authoritative inputs
  and compare to the stored snapshot **without writing**; ledger rows unchanged).
- **Idempotency records show no partially-completed financial op** —
  `IDEMPOTENCY_PARTIAL` (any record in an in-progress/started-but-not-committed
  terminal-less state).
- **Audit records exist for admin compensating actions** —
  `AUDIT_MISSING_FOR_MUTATION` (every admin control mutation of record has a
  matching `AuditEvent`).
- **No live/restricted-live execution state enabled** —
  `LIVE_EXECUTION_ENABLED` (assert `restricted_live`/`public_live` disabled at
  config + `FeatureFlagOverride`; critical severity if ever true).
- **Fee/HWM internally consistent** — extend existing fee checks with an
  explicit high-water-mark monotonicity/consistency assertion
  (`HWM_INCONSISTENT`).

### 6.3 Redaction (BINDING)

General logs and the machine-readable summary MUST NOT contain secrets, full
wallet addresses, or investor-sensitive amounts. Detailed values (exact
balances, full identifiers) appear **only** in the protected reconciliation/
recovery report file, and only when operationally necessary. This mirrors WS3's
"omit wallet-derived identity from logs" contract.

---

## 7. Design decision 6 — Recovery commands (typed internal CLI)

New argparse groups under `tools/purp_admin/__main__.py` (`build_parser()`),
each `commands/*.py` with a `handler`:

```bash
purp-admin reconcile ...          # run diagnostics / integrity suite, print report
purp-admin backup create ...      # pg_dump full/schema/data + metadata + checksum
purp-admin backup verify ...      # checksum + metadata validation of a backup
purp-admin restore verify ...     # restore into isolated DB + full Section 5 flow
purp-admin recovery report ...    # emit the machine-readable integrity report
```

**Architectural note (from CLI audit).** Today every `purp-admin` command is a
pure HTTP client (`AdminClient` over `httpx`) with **no** DB access. WS4
introduces a deliberately different, **local direct-execution** command class
for `backup`/`restore`/`restore verify`: these shell out to `pg_dump`/
`pg_restore` (argument lists, never shell strings) and/or open a direct
read-only DB session against an explicit `--database-url`/restore target. They
do **not** call the API and get **no** FastAPI route — which is exactly what
keeps them off the public SDK/UI surface. `reconcile` remains the existing HTTP
control command; `recovery report` runs the integrity service **directly against
a DB URL** (so it can validate a freshly restored, API-less temp database) and
may *also* be reachable via the read-only endpoint against the live API.
Because the integrity suite must run against an arbitrary restore target, it is
built as a standalone function `run_integrity(session|url)` independent of the
FastAPI app/engine.

Constraints:

- Backup/restore commands are **never** exposed through the public agent SDK or
  browser UI (CLI-only; no FastAPI route added for backup/restore).
- Production-targeting commands require: explicit environment selection
  (`--environment` must match resolved config), explicit typed confirmation,
  a `--reason`, a clearly printed target (host/db, credentials redacted), and no
  credentials in process argv where avoidable (env/`.pgpass`).
- `reconcile`/`recovery report` may call the existing read-only endpoint via
  `client.py` (authenticated) **or** run the integrity service directly against
  a DB URL for restore-verification contexts; both are read-only.

Where `pg_dump`/`pg_restore` live: thin, well-tested Python wrappers in
`tools/purp_admin/commands/backup.py` and `restore.py` that shell out with
argument lists (no shell string interpolation), plus optional convenience
scripts under `scripts/backup/` following existing `scripts/` conventions.

---

## 8. Design decision 7 — Recovery objectives (no false guarantees)

```text
Local restore validation target: complete Section 5 flow successfully on
                                 representative data
Target RPO guidance:             determined by future production backup cadence
Target RTO guidance:             measured during the restore drill
```

Observed restore time and backup size are **recorded** during local
verification. No RPO/RTO number is invented before infrastructure exists.

---

## 9. Design decision 8 — Evidence categories (per claim)

Every backup/recovery claim is tagged IMPLEMENTED / LOCALLY EXECUTED /
SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED. Binding rule: **a SQLite-only
exercise cannot count as PostgreSQL restore verification.** The verification
doc (`docs/v1/phase6-ws4-verification.md`) records, per artifact, the highest
category actually achieved.

**PostgreSQL execution plan — RESOLVED (2026-07-26, empirical).** This
environment has **no** PostgreSQL server, **no** `pg_dump`/`pg_restore`/`psql`/
`initdb`, and **no** Docker (only the `psycopg2-binary` driver is installed).
A full PostgreSQL round-trip is therefore **impossible here** and is **not**
claimed. Locked evidence fork:

- **LOCALLY EXECUTED:** the integrity suite, report assembly, redaction, backup
  **metadata + SHA-256 checksum** logic, CLI wiring, and the restore-verify
  **orchestration** — all runnable and unit-tested against SQLite (a temp DB
  file for the restore-target orchestration).
- **SYNTAX-VALIDATED:** the `pg_dump`/`pg_restore` **argument-vector
  construction** — unit tests assert the exact argv and env handling, but the
  binaries are never executed.
- **DOCUMENTED:** all runbooks.
- **UNVERIFIED:** the actual PostgreSQL backup/restore round-trip against a real
  PG 16 server.

Binding: the SQLite orchestration proof is labeled precisely as
"orchestration verified on SQLite; PostgreSQL dump/restore path
SYNTAX-VALIDATED; full PG round-trip UNVERIFIED." It is **never** reported as
PostgreSQL restore verification.

---

## 10. Deliverables (files)

Backend (`apps/api`):

- `app/v1/recovery/__init__.py`, `app/v1/recovery/integrity.py` — machine-readable
  suite + finding schema + severity/scope catalog (read-only).
- `app/v1/recovery/report.py` — report assembly + redaction.
- New read-only checks wired via existing invariant helpers where possible.
- Tests: `app/tests/test_recovery_integrity.py`,
  `app/tests/test_recovery_report_redaction.py`,
  `app/tests/test_recovery_backup_meta.py` (checksum/metadata, SQLite-safe),
  `app/tests/test_restore_verify_flow.py` (flow orchestration with a temp DB;
  PG-gated portions skipped when PG absent).

CLI (`tools/purp_admin`):

- `commands/reconcile.py`, `commands/backup.py`, `commands/restore.py`,
  `commands/recovery.py`; wired into `build_parser()`.
- Tests: extend `apps/api/app/tests/test_purp_admin_cli.py`.

Scripts / config:

- `scripts/backup/` optional wrappers; `.gitignore` entries for backup
  artifacts; `PURP_BACKUP_DIR` handling in `config.py` (documented, defaulting
  outside the repo).

Docs:

- `docs/v1/runbooks/reconciliation.md`, `backup-restore.md`, `recovery.md`.
- `docs/v1/phase6-ws4-verification.md` (evidence report).

**Must not change:** WS3 logging contract, metric registry, `/metrics` auth,
label catalog, alert rules, frontend analytics transport (frozen). No changes
to WS2 mutation semantics. No new financial writers.

---

## 11. Acceptance direction (workstream end)

```text
focused reconciliation tests
→ PostgreSQL backup creation            (LOCALLY EXECUTED if PG reachable)
→ checksum verification
→ restore into an isolated database
→ Alembic/schema verification
→ accounting integrity suite
→ read-only application smoke
→ restore evidence report
→ one complete backend suite            (directly observed)
→ whole-workstream review
→ freeze
```

Freeze requires: full backend suite directly observed (target ≥ 2213 baseline,
0 failed), clean tracked tree, contract byte-consistency preserved, and the
verification doc's evidence categories honestly recorded.

---

## 12. Risks / open questions

- **PostgreSQL availability** in this Windows environment is the pivotal
  unknown; §9 defines the honest fork. Will be resolved empirically first in
  the build.
- Migration doctor reuse assumes the restore target is reachable via a
  settable `database_url`; the restore-verify command must construct an
  Alembic config bound to the restore target (not the live engine).
- No remediation writers ship — by design; the compensating-operation contract
  is documented for a future, separately-approved workstream item.
