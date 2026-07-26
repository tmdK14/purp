# Runbook: Recovery Drill (end-to-end)

Operator procedure for exercising Purp's backup → restore → verify recovery
path end to end, and for reasoning about a detected discrepancy. This runbook
ties together the read-only reconciliation report (`reconciliation.md`) and
the backup/restore tooling (`backup-restore.md`). All commands are WS4
**CLI-only, local direct-execution** tools run from the repo root with
`python -m purp_admin ...`; none go through the API, SDK, or UI.

## Evidence disclosure (BINDING — read first)

This environment has **no PostgreSQL server**, **no `pg_dump`/`pg_restore`**,
and **no Docker**. Evidence categories:

- **LOCALLY EXECUTED:** the integrity suite, report/redaction, checksum +
  metadata logic, and the restore-verify **orchestration** on SQLite — a real
  drill (`restore verify ok=True`, all 6 stages, Alembic
  `current == head == ws2admin0001`, integrity ok, ~357ms).
- **SYNTAX-VALIDATED:** the `pg_dump` / `pg_restore` argv construction
  (unit-tested; never executed here).
- **DOCUMENTED:** this runbook.
- **UNVERIFIED:** the actual PostgreSQL backup/restore round-trip against a
  real PG 16 server.

The SQLite orchestration drill is **NOT** PostgreSQL restore verification and
is never presented as such. Reproducing this drill against real PostgreSQL is
what moves the round-trip from UNVERIFIED to LOCALLY EXECUTED.

## Recovery objectives (no invented numbers)

```text
Local restore-validation target: complete the restore-verify chain
                                 successfully on representative data.
Target RPO:                      NOT yet defined — no production backup
                                 cadence exists.
Target RTO:                      NOT yet defined — measure during drills.
```

Record the **observed** restore time and backup size during each drill. Do
**not** invent RPO/RTO numbers before production backup infrastructure exists.

## Diagnostic-only stance (BINDING)

Recovery diagnostics **detect and recommend**; they perform **no** financial
repair. Restore always targets an **isolated** database and never the live
DB. There is no production cutover in the local WS4 flow. Any future
remediation is a separately named, explicitly confirmed compensating
operation with its own reason, idempotency record, and audit event.

## End-to-end drill

Run the stages in order; each gates the next.

1. **Create a backup.**
   ```
   python -m purp_admin backup create --reason "recovery drill" \
     --kind full [--database-url URL] [--output-dir DIR] --execute
   ```
   Records the `<dump>.meta.json` (sha256, size, DB version, Alembic
   revision, UTC time, source environment) and `<dump>.sha256`. Note the
   backup **size**.

2. **Verify the backup.**
   ```
   python -m purp_admin backup verify --dump PATH
   ```
   Exit `0` required before proceeding.

3. **Restore into an isolated target and run the full chain.**
   ```
   python -m purp_admin restore verify --dump PATH --target-url URL \
     --reason "recovery drill" [--force-empty] [--skip-restore-exec]
   ```
   Chain (each stage gates the next):
   ```text
   validate metadata + checksum
   → guard target (refuse if target == live DB)
   → pg_restore
   → Alembic head verification
   → schema-drift check
   → accounting integrity suite
   → read-only smoke check
   → restore report
   ```
   Note the **observed restore time** from the report.

4. **Read the integrity result.** The accounting integrity stage runs the
   same `run_integrity` suite as `recovery report`; treat any critical/high
   finding per `reconciliation.md` (escalation, hierarchy, no repair).

### Observed drill (LOCALLY EXECUTED, SQLite)

- `restore verify` → `ok=True`, all 6 stages completed.
- Alembic `current == head == ws2admin0001`.
- Accounting integrity: ok.
- Wall time: ~357ms.

This is the SQLite orchestration path (`--skip-restore-exec`): it proves the
chain wiring, **not** a PostgreSQL dump/restore. The PG round-trip remains
UNVERIFIED.

## Integrity checks catalog (summary)

The integrity suite (`app/v1/recovery/integrity.py`) runs **only** SELECTs and
maps each finding into the schema documented in `reconciliation.md`
(`code`, `severity`, `scope`, `target`, `expected`, `actual`,
`recommended_action`).

Reused from the read-only diagnostics:

- Ledger/cash: `CASH_LEDGER_MISMATCH`.
- Paper balance vs ledger: `PAPER_BALANCE_LEDGER_MISMATCH`,
  `PAPER_BALANCE_NEGATIVE`.
- Positions and fills: `POSITION_INVARIANT_VIOLATION`,
  `ORDER_FILLED_QUANTITY_MISMATCH`, `ORDER_FEES_MISMATCH`.
- Shares: `SHARE_BALANCE_NEGATIVE`, `VAULT_TOTAL_SHARES_MISMATCH`.
- NAV components: `NAV_COMPONENTS_MISMATCH`.
- Fees/HWM: `FEE_SPLIT_MISMATCH`, `FEE_SETTLEMENT_PRICE_DRIFT`.
- Runtime coherence: `RISK_STATE_INCOHERENT`.

New WS4 read-only checks:

- `LEDGER_UNBALANCED` — vault cash re-derived from transactions/settlement
  must reconcile with the ledger sum.
- `NAV_RECOMPUTE_DIVERGES` — NAV recomputed in-memory from authoritative
  inputs must match the stored snapshot, without writing.
- `IDEMPOTENCY_PARTIAL` — no idempotency record left in a
  started-but-not-committed state.
- `AUDIT_MISSING_FOR_MUTATION` — every admin mutation of record has a
  matching `AuditEvent`.
- `LIVE_EXECUTION_ENABLED` — `restricted_live`/`public_live` must be disabled
  at config and in `FeatureFlagOverride` (critical if ever true).
- `HWM_INCONSISTENT` — high-water-mark monotonicity/consistency assertion.

## Related

- `reconciliation.md` — reading findings, authoritative hierarchy, escalation.
- `backup-restore.md` — backup/restore commands, guards, sensitivity rules.
- `docs/superpowers/specs/2026-07-26-phase6-ws4-reconciliation-recovery-design.md`
  — authoritative design spec.
