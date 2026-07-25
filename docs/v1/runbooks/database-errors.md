# Runbook: DatabaseErrors

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `DatabaseErrors`
- **Severity:** critical
- **Metric:** `purp_db_errors_total{op}` (counter; `op` in `read`/`write`/`migrate`/`connect`)
- **Expr:** `increase(purp_db_errors_total[5m]) > 0`
- **for:** `5m`

## What it means

Database errors were recorded in the `read`, `write`, `migrate`, or
`connect` operation class over 5 minutes, sustained for 5 minutes. This can
indicate connection-pool exhaustion, a DB outage, a bad migration, or a
query-level failure.

## First steps

1. Check the `op` label on the firing series to scope which operation
   class is failing.
2. Check `database.py`-level logs (structured `severity=ERROR` records) for
   the underlying exception/connection detail.
3. Check DB provider/infra status (connection limits, disk, replication
   lag) if `op="connect"` is affected.
4. Escalate immediately -- this is a critical-severity alert and can impact
   every read/write path in the API.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
