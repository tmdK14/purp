# Runbook: Reconciliation (recovery report / integrity suite)

Operator procedure for running the WS4 **read-only** reconciliation and
integrity diagnostics, reading their findings, and deciding what (if anything)
to escalate. This runbook covers the local, CLI-only integrity suite
(`app/v1/recovery/integrity.py::run_integrity`), which is distinct from the
WS2 admin control 14 HTTP endpoint (`POST /v1/admin/reconciliation/run`, see
`docs/v1/admin-controls.md`).

## Scope and safety

- **CLI-only, local direct-execution.** `recovery report` opens a direct
  read-only DB session against an explicit `--database-url`. It does **not**
  go through the API and has **no** SDK/UI surface. Run it from the repo root
  with `python -m purp_admin ...`.
- **Diagnostic-only.** The suite performs **only** SELECTs. It detects and
  *recommends*; it performs **no** financial repair. There is no `--fix`, no
  `--apply`, no remediation path in WS4. Any future remediation must be a
  separately named, explicitly confirmed compensating operation with its own
  `--reason`, idempotency record, and audit event — never a flag on this
  diagnostic.

## When to run

- After a suspected discrepancy (alert `ReconciliationMismatch`, an accounting
  invariant failure, an operator report).
- As the accounting integrity stage of a restore drill (see
  `recovery.md` / `backup-restore.md`); the same `run_integrity` powers both.
- As a periodic manual health check.

## How to run

```
python -m purp_admin recovery report \
  [--database-url URL] [--environment ENV] [--json]
python -m purp_admin recovery report --full --output FILE \
  [--database-url URL] [--environment ENV]
```

- The **default** report is **REDACTED** — no secrets, no full wallet
  addresses, no investor-sensitive exact amounts. It is safe to print and log.
- `--full` produces the **un-redacted** report and therefore **requires
  `--output FILE`**; the full report is written to a protected file and is
  **never** printed to the terminal.
- `--json` emits the machine-readable form of the (redacted) summary.

### Exit codes

- `0` — ok: no critical or high findings.
- `3` — not ok: at least one critical/high finding.
- `2` — misuse (bad arguments, e.g. `--full` without `--output`).

## How to read a finding

Every finding carries this stable schema:

| Field | Meaning |
|---|---|
| `code` | Stable identifier, e.g. `LEDGER_UNBALANCED`. |
| `severity` | `critical` / `high` / `medium` / `low` / `info`. |
| `scope` | `global` / `vault` / `agent` / `market` / `accounting-period`. |
| `target` | `{ kind, id }`, e.g. `{"kind":"vault","id":12}`. |
| `expected` | What the authoritative record implies. |
| `actual` | What the lower/derived record currently holds. |
| `recommended_action` | Names the **authoritative** side and the safe direction of repair. |

Read `expected` vs `actual` in light of the hierarchy below: the finding's
`recommended_action` always names which record is authoritative and which side
is the one that would be rebuilt.

## Authoritative-record hierarchy (BINDING)

```text
Immutable accounting ledger
→ confirmed paper transactions
→ share ledger and balances
→ positions and fills
→ derived NAV snapshots
→ cached / public projections
```

- When two records disagree, the **higher record wins**; the lower is treated
  as needing rebuild.
- Derived views (NAV snapshots, marketplace/cached projections) are
  **rebuilt forward** by recomputation.
- The **immutable ledger is NEVER edited** to match a derived view.
- Every `recommended_action` states which side is authoritative, so an
  operator never has to infer the direction.

## Escalation

1. Triage by severity: any `critical`/`high` finding (exit `3`) is
   execution-integrity sensitive — do not silently ignore or re-run away.
2. Capture evidence: run once with `--full --output <protected-file>` to
   obtain exact values for investigation; keep that file protected and out of
   general logs.
3. Correlate: cross-reference the affected `target` against the audit trail
   (`AuditEvent`) and recent admin controls to explain the divergence.
4. Decide direction using the hierarchy: only derived projections are
   candidates for a (future, separately-approved) forward rebuild; ledger
   history is never rewritten to match a derived view.
5. Do **not** attempt repair from this tool. WS4 ships no repair writer;
   remediation is a separate, explicitly-confirmed compensating operation.

## Related

- `backup-restore.md` — backup and isolated-restore procedures.
- `recovery.md` — end-to-end recovery drill and integrity-check catalog.
- `docs/v1/admin-controls.md` — control 14 (HTTP reconciliation diagnostics).
- `docs/v1/runbooks/reconciliation-mismatch.md` — the alert stub.
