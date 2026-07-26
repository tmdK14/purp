# Runbook: AccountingInvariantFailure

**Status:** stub -- this runbook is a placeholder created alongside the WS3
Task 7 alert rules (`apps/api/observability/alerts/purp.rules.yml`). It has
not been exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert; it exists as a committed, locally-validated
rule only (see `docs/v1/alerts.md`).

## Alert

- **Name:** `AccountingInvariantFailure`
- **Severity:** critical
- **Metric:** `purp_accounting_invariant_failures_total` (counter, no labels)
- **Expr:** `increase(purp_accounting_invariant_failures_total[5m]) > 0`
- **for:** `0m` (fires immediately -- any invariant failure is critical)

## What it means

An accounting invariant check (see `app/v1/vaults/invariants.py` and related
vault-accounting code paths) has failed. This indicates the ledger/NAV
bookkeeping is no longer internally consistent -- e.g. a balance
reconciliation, deposit/withdrawal accounting, or fee-application invariant
did not hold.

## First steps

1. Check structured logs for `event` values under the `vault.*`/accounting
   domain around the alert's firing time (severity `CRITICAL`/`ERROR`) to
   find which invariant failed and for which internal vault/deployment id.
2. Do not process further deposits/withdrawals against the affected vault
   until the discrepancy is understood.
3. Cross-reference with `purp_reconciliation_mismatch_total` and
   `purp_nav_unavailable_total` for correlated signals.
4. Escalate to an engineer with vault-accounting context; this is a
   data-integrity issue, not a transient blip.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
