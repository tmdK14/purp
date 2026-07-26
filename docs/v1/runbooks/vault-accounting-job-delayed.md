# Runbook: VaultAccountingJobDelayed

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `VaultAccountingJobDelayed`
- **Severity:** warning
- **Metric:** `purp_job_last_success_timestamp{job="vault_accounting"}` (gauge)
- **Expr:** `time() - purp_job_last_success_timestamp{job="vault_accounting"} > 5400`
- **for:** `10m`

## What it means

The `vault_accounting` background job has not completed successfully in
more than 5400 seconds (90 minutes), sustained for 10 minutes. Vault NAV
and/or fee accounting may be stale.

## First steps

1. Check structured logs for `job="vault_accounting"` events -- look for
   repeated `job.vault_accounting.failed`/error entries or the job simply
   not running.
2. Check `purp_job_runs_total{job="vault_accounting"}` for a `result="failure"`
   spike, and `purp_job_duration_seconds{job="vault_accounting"}` for
   unusually long runs.
3. Verify the API process is up and its background job scheduler loop is
   still running (single-process model, see `docs/superpowers/specs/2026-07-25-phase6-ws3-observability-design.md` D2).

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
