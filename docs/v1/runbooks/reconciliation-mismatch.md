# Runbook: ReconciliationMismatch

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `ReconciliationMismatch`
- **Severity:** critical
- **Metric:** `purp_reconciliation_mismatch_total` (counter, no labels)
- **Expr:** `increase(purp_reconciliation_mismatch_total[10m]) > 0`
- **for:** `0m`

## What it means

The reconciliation job/loop (`services/reconciliation.py`, `job="reconcile"`)
detected a mismatch between recorded execution/fill state and observed
state. This can mean fills were recorded incorrectly, an execution was
double-counted, or an external venue/paper-engine state diverged from the
API's ledger.

## First steps

1. Check structured logs for `event="job.reconcile.failed"` or similar
   around the firing time to find the specific mismatch detail.
2. Check `purp_job_runs_total{job="reconcile"}` / `purp_job_duration_seconds{job="reconcile"}`
   for job health context.
3. Treat this as execution-integrity sensitive; do not silently ignore
   repeated firings.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
