# Runbook: Accounting Incident Response

Operator procedure for responding to a **suspected accounting discrepancy** --
an accounting-invariant alert, a reconciliation mismatch, or a credible operator
report that ledger/NAV/balance state may be wrong. The controlling principle:
**freeze first, diagnose read-only, and never edit the ledger to match a derived
view.** Any repair is a separately-confirmed compensating action, decided after
diagnosis -- not an improvised edit.

## Ordering (BINDING)

```text
FREEZE (WS2 emergency flags / close-only)
  -> DIAGNOSE read-only (WS4 reconciliation / recovery report)
    -> CLASSIFY findings against the authoritative hierarchy
      -> (only then) a separately-confirmed compensating action
```

Never skip ahead. Do not attempt any repair before the freeze and the read-only
diagnosis are complete and reviewed.

## 1. FREEZE via WS2 emergency flags

Stop the bleeding before investigating. Use the WS2 admin controls
(`docs/v1/admin-controls.md`); each requires `reason`, `confirm`, and an
idempotency key and writes an audit event.

- **Pause the affected agent(s)** -- control 1
  (`purp-admin agent pause <agent_id> --reason "..."`). Reversible via resume
  (control 2).
- **Set the affected vault close-only** -- control 5a
  (`purp-admin vault close-only set <vault_id> --reason "..."`), so positions
  can only be reduced/closed, not opened/increased.
- **Disable deposits and withdrawals** as warranted:
  - Vault-scoped deposits close -- control 3
    (`purp-admin deposits close <vault_id> --reason "..."`).
  - Global emergency flags -- controls 10 and 11
    (`purp-admin deposits-global disable`, `purp-admin withdrawals-global disable`).
    These **narrow** the effective flag to off and can never force-enable; the
    response reports `env_baseline`, `global_override`, and `effective` together
    (see "Emergency-flag effective-state semantics" in `admin-controls.md`).
  - If broader, disable paper trading globally -- control 9
    (`purp-admin paper-trading disable --reason "..."`), blocking new
    `open`/`increase` intents at the runtime chokepoint.

Choose the **narrowest** freeze that contains the incident (single vault/agent)
before reaching for global flags, unless the scope is genuinely global.

## 2. DIAGNOSE with WS4 read-only reconciliation

Run the WS4 recovery/reconciliation diagnostics. These are **read-only**
(SELECT-only): they detect and recommend; there is **no** `--fix` or `--apply`
(see `reconciliation.md` / `recovery.md`).

```
python -m purp_admin recovery report [--database-url URL] [--environment ENV] [--json]
# capture exact values for investigation into a protected file:
python -m purp_admin recovery report --full --output <protected-file>
```

- Exit `0` = no critical/high finding; exit `3` = at least one critical/high
  finding (execution-integrity sensitive -- do not ignore).
- The default report is **REDACTED** and safe to log; `--full` is un-redacted,
  requires `--output`, and is never printed to the terminal.
- The equivalent HTTP surface is WS2 control 14
  (`POST /v1/admin/reconciliation/run`, `dry_run` pinned true).

## 3. CLASSIFY findings

Read each finding's `code`, `severity`, `scope`, `target`, `expected`, `actual`,
and `recommended_action` (schema in `reconciliation.md`). Interpret every
divergence through the **authoritative-record hierarchy** (BINDING):

```text
Immutable accounting ledger
  -> confirmed paper transactions
    -> share ledger and balances
      -> positions and fills
        -> derived NAV snapshots
          -> cached / public projections
```

- When two records disagree, the **higher record wins**; the lower is the one
  that would be rebuilt.
- Derived views (NAV snapshots, marketplace/cached projections) are candidates
  for a **forward rebuild** by recomputation.
- **The immutable ledger is NEVER edited to match a derived view.** If a derived
  value disagrees with the ledger, the derived value is wrong, not the ledger.
- Correlate the affected `target` with the audit trail (`AuditEvent`) and recent
  admin controls to explain the divergence.

Cross-ref `accounting-invariant-failure.md` (the invariant alert) and
`reconciliation-mismatch.md` (the reconciliation-loop alert) for the
alert-specific first steps.

## 4. Compensating action (separately confirmed -- only after 1-3)

There is **no repair writer** in WS4; the diagnostics never mutate financial
state. Any remediation is a **separate, explicitly named, explicitly confirmed
compensating operation** with its own `reason`, idempotency record, and audit
event -- decided by an engineer with vault-accounting context, not improvised
from this runbook.

Rules for any compensating action:

- Only **derived projections** (NAV snapshots, cached/marketplace views) are
  candidates for a forward rebuild -- e.g. control 13, vault NAV recalculate
  (`purp-admin vault nav-recalculate`), which **appends** one authoritative
  `NavSnapshot` and mutates no history (`admin-controls.md`).
- **Never** rewrite ledger history or edit an immutable row to make a derived
  view reconcile.
- Confirm the direction of repair from the finding's `recommended_action`, which
  always names the authoritative side.
- Keep the freeze in place until the compensating action is verified by a
  re-run of the read-only report (exit `0`).

## 5. Unfreeze

Only after the report is clean and the compensating action (if any) is verified,
reverse the freeze deliberately: resume the agent (control 2), clear close-only
(control 5b), and re-enable deposits/withdrawals/trading (controls 3/9/10/11 --
"enable" clears the override and reverts to the env baseline; it cannot force a
flag on that the environment disables).

## Related

- `docs/v1/admin-controls.md` -- the 14 WS2 controls and emergency-flag semantics.
- `reconciliation.md` -- reading findings, hierarchy, escalation (read-only).
- `recovery.md` -- end-to-end recovery drill and integrity-check catalog.
- `accounting-invariant-failure.md` -- the `AccountingInvariantFailure` alert.
- `reconciliation-mismatch.md` -- the `ReconciliationMismatch` alert.
- `backend-rollback.md` -- when the discrepancy stems from a bad migration/release.
