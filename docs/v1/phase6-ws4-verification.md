# Phase 6 WS4 — Reconciliation & Recovery: Verification Evidence

- **Date:** 2026-07-26
- **Scope:** local build + verify, no deploy. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Base heads:** backend code `aa010f9` (docs `e09dba7`), frontend `5eb7925` (untouched by WS4), agent-kit `64e1703` (untouched).
- **Spec:** `docs/superpowers/specs/2026-07-26-phase6-ws4-reconciliation-recovery-design.md`.
- **Method:** orchestrator-owned spec; delegated bounded workers for the read-only integrity suite (Task A), the backup/restore pure logic (Task B), and the runbooks (Task C); orchestrator-owned central config, `database.py`, `.gitignore`, CLI argparse wiring, CLI tests, and the SQLite orchestration drill. Each accepted after independent review + directly-observed tests.

## Required honest evidence sentence
**"The reconciliation/recovery integrity suite, backup metadata+checksum logic, and the restore-verify orchestration are implemented and locally executed against SQLite. The `pg_dump`/`pg_restore` command construction is syntax-validated but never executed: this environment has no PostgreSQL server, no `pg_dump`/`pg_restore` binaries, and no Docker. A SQLite orchestration drill is NOT PostgreSQL restore verification and is not presented as such; the real-PostgreSQL backup/restore round-trip remains UNVERIFIED."**

## Environment finding (pivotal, empirical)
No PostgreSQL server, no `pg_dump`/`pg_restore`/`psql`/`initdb`, and no Docker are present (only the `psycopg2-binary` driver). This fixes the evidence fork below and is why no PostgreSQL round-trip is claimed.

## Deliverables & evidence

| Item | Deliverable | Category |
|---|---|---|
| A | `app/v1/recovery/integrity.py` — read-only `run_integrity(session)` producing machine-readable `Finding`s (code/severity/scope/target/expected/actual/recommended_action) via a single-source severity+scope catalog; reuses WS2 diagnostics + adds `LEDGER_UNBALANCED`, `NAV_RECOMPUTE_DIVERGES`, `IDEMPOTENCY_PARTIAL`, `AUDIT_MISSING_FOR_MUTATION`, `LIVE_EXECUTION_ENABLED`, `HWM_INCONSISTENT`. Proven no-write. | LOCALLY EXECUTED (SQLite) |
| A | `app/v1/recovery/report.py` — `build_report(redacted=…)`; redaction strips wallet addresses / numeric magnitudes from general output, full detail only in the protected (`redacted=False`) report. | LOCALLY EXECUTED |
| B | `tools/purp_admin/backup_tools.py` — `pg_dump`/`pg_restore` argv builders (password stripped from argv; secret via `PGPASSWORD`/`.pgpass`), `redact_url`, sha256, metadata (db version, alembic revision, created_at UTC, source env), `verify_backup`. | argv: **SYNTAX-VALIDATED**; checksum/metadata/redaction: **LOCALLY EXECUTED** |
| B | `tools/purp_admin/restore_verify.py` — `run_restore_verify(...)` orchestration (verify_backup → guard_target → restore → alembic_head → integrity → smoke → report) with injected runner; `run_recovery_report(...)`. Live-DB guard refuses restoring over the configured DB. | orchestration: **LOCALLY EXECUTED (SQLite)**; pg_restore exec: **SYNTAX-VALIDATED** |
| B/O | CLI: `purp-admin backup create|verify`, `restore verify`, `recovery report` (local direct-execution, never HTTP/SDK/UI); fail-closed environment gate; `--full` report requires `--output`. | LOCALLY EXECUTED |
| O | `app/config.py` `backup_dir` (`PURP_BACKUP_DIR`, empty default, outside repo); `.gitignore` backup-artifact guards (never committed); `database.py` `diagnose_migration_state(target_engine=…)` (backward-compatible) for restore-target head checks. | LOCALLY EXECUTED |
| C | Runbooks `docs/v1/runbooks/{reconciliation,backup-restore,recovery}.md`. | DOCUMENTED |

## Diagnostic-first & safety (BINDING, honored)
- Reconciliation/recovery is **read-only**: `run_integrity` performs only SELECTs (asserted by a no-write spy test). **No financial repair ships.** The compensating-operation contract is documented, not coded.
- Authoritative-record hierarchy encoded in every `recommended_action`: immutable ledger → confirmed paper transactions → share ledger/balances → positions/fills → derived NAV → cached projections. Derived views are rebuilt forward; the ledger is never edited to match a derived view.
- Backups: never committed (gitignored + `PURP_BACKUP_DIR` outside tree), never include `.env`, sha256 + metadata, **no credentials in argv or logs** (unit-asserted: `secretpw` appears in no argv/URL token).
- Live-execution gate: `LIVE_EXECUTION_ENABLED` critical finding if any of `restricted_live_enabled`/`public_live_enabled`/`agent_live_trading_enabled` is true or a `*live*` feature-flag override is enabled.

## Focused test evidence (directly observed)
- Task A: `test_recovery_integrity.py` + `test_recovery_report_redaction.py` — **20 passed** (each new check proven firing AND absent; no-write spy asserts zero INSERT/UPDATE/DELETE).
- Task B logic: `test_ws4_backup_tools.py` + `test_ws4_restore_verify.py` — **26 passed** (exact argv per kind; no-password-in-argv; sha256/metadata round-trip; verify pass/tamper-fail; restore-verify ok on clean SQLite; backup-verify short-circuit; live-DB guard refusal).
- CLI: `test_ws4_cli.py` — **7 passed** (redaction in output; env gate refusal; execute writes sidecars; verify good/tampered; restore/recovery glue exit codes; `--full` requires `--output`).
- Backward-compat: `test_purp_admin_cli.py` **23 passed**, `test_migration_doctor.py` **8 passed** (unchanged by the `target_engine` addition).
- Combined WS4 bundle run together: **84 passed** in ~36s.

## SQLite restore-verify orchestration drill (LOCALLY EXECUTED — NOT a PostgreSQL claim)
Migrated an isolated `sqlite:///./_ws4_verify.db` to head (14 revisions), then ran the full orchestration against it with the live DB left at the default (`sqlite:///./purp.db`):
- `restore verify` → **ok=True**; stages executed: `verify_backup → guard_target → restore → alembic_head → integrity → smoke`.
- Alembic: `ok=True, current_revision=head_revision=ws2admin0001, partial=False, pending=[], drift=False`.
- Integrity: **ok=True** (clean empty DB, 0 critical/high). Smoke: **ok=True** (`vault_count=0, user_count=0`).
- Timings: `verify_ms≈10.9`, `restore_ms=0.0` (skipped binary), `total_ms≈357`. Backup size 2400 B, sha256 recorded. Restore argv (redacted) = `pg_restore --no-owner --no-privileges --dbname=sqlite:///./_ws4_verify.db ./_ws4_verify.dump` — no credentials.
- `recovery report` against the migrated target: **ok=True**, 13 checks, `duration_ms≈112`, all-zero severity counts.
- Live-DB guard: pointing `target_url` at the configured DB is refused at the `guard_target` stage.

**Recovery objectives:** local restore-validation target met (chain completes on representative/empty data). RPO/RTO deliberately **not defined** — no production backup cadence exists; observed drill time (~357 ms on empty SQLite) and backup size recorded, not extrapolated.

## Workstream verification
- **Backend full suite** (`python -m pytest -q` from `apps/api`): a directly-observed complete run before the review fixes was **2266 passed, 2 skipped, 0 failed** in 1011s (≈16m51s). The definitive post-fix run (final freeze head) is recorded below. The 2 skips are the pre-existing carried skips (promtool alert-rules test + the one Phase 5 skip); WS4 added no new skips.
  - **Definitive run (post-review-fix, freeze head):** **2271 passed, 2 skipped, 0 failed** in 981.15s (≈16m21s) — directly observed in one complete run. (+5 vs the pre-fix 2266: the 4 new guard tests + 1 idempotency regression test.) Same 2 carried skips; 0 new skips. LOCALLY EXECUTED.
- **Whole-workstream review (reviewer, independent):** verdict **Ready to freeze with fixes**. Core binding safety confirmed: recovery suite + restore/smoke strictly read-only (grep + no-write spy), no financial mutation/repair writer anywhere, credentials stripped from every argv/URL/report, no FastAPI route added (CLI-only), backups gitignored, `diagnose_migration_state(target_engine=…)` backward-compatible, evidence honest (SQLite drill never presented as PG verification, no invented RPO/RTO). Findings — **all fixed and re-verified**:
  - **Important 1 — `IDEMPOTENCY_PARTIAL` was vacuous:** the completion writer sets `resource_type` only at completion, so a real interrupted op is `processing` with empty `resource_type`; the old `resource_type` gate meant the check could never fire on real data. **Fixed:** dropped the gate — a stale (`> threshold`) `processing`/`completed_at is None` row is the partial signal; added a regression test for the realistic empty-`resource_type` case and flipped the (previously wrong) "stale-but-no-resource ⇒ absent" assertion.
  - **Important 2 — restore live-DB guard fragile:** exact-string equality (bypassable by password/scheme/slash/case differences) + isolation marker scan over the whole URL (a live host/user containing `recovery`/`staging` looked "isolated"). **Fixed:** `_normalize_url` (strip password, `postgres`→`postgresql`, drop query/fragment + trailing slash, lowercase) applied to both sides of the block; isolation scan restricted to the dbname (URL path) only. New guard tests prove normalized-live blocking and host/user markers no longer bypass.
  - **Minor 3 — env gate:** `--environment` now cross-checked against a deployed host's resolved `PURP_ENVIRONMENT` (rejects mislabeling a non-dev host; dev workstation unchanged).
  - **Minor 4 / informational:** documented the live-execution-check settings scope (process vs target); narrowed `.gitignore` (removed broad `*.sql`/`*.sha256` so no legitimate file is hidden; kept dump-specific + `backups/`).

## UNVERIFIED / carried forward
- **PostgreSQL backup/restore round-trip** against a real PG 16 server — **UNVERIFIED** (no PG/`pg_dump`/`pg_restore`/Docker in this environment). The argv construction is SYNTAX-VALIDATED; the orchestration is proven on SQLite only.
- Backup scheduling/retention automation, offsite storage, provider snapshots, PITR, cross-region replication — **not built / not claimed**.
- Automatic financial remediation — intentionally **out of scope** (diagnostic-first).
