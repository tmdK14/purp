# Runbook: RepeatedAdminAuthFailures

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `RepeatedAdminAuthFailures`
- **Severity:** warning
- **Metric:** `purp_admin_auth_failures_total{principal_type}` (counter)
- **Expr:** `increase(purp_admin_auth_failures_total[10m]) > 10`
- **for:** `0m`

## What it means

More than 10 admin authentication failures were recorded in a 10-minute
window (`services/admin_auth.py`). This may indicate a credential-guessing
attempt, a compromised/misconfigured admin client, or a broken admin login
flow.

## First steps

1. Check `principal_type` on the firing series (`human_admin`,
   `machine_admin`, or `none`) to scope the source.
2. Check structured logs for `event="admin.control.applied"`/auth-failure
   events around the window for IP/timing patterns (never wallet-derived
   identity, per D3 -- logs do not carry that).
3. If this looks like an attack, consider rotating `PURP_ADMIN_TOKEN`/session
   pepper and reviewing rate-limit (`scope="admin_login"`) rejections.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
