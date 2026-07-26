# Runbook: NavUnavailableElevated

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `NavUnavailableElevated`
- **Severity:** warning
- **Metric:** `purp_nav_unavailable_total` (counter, no labels)
- **Expr:** `increase(purp_nav_unavailable_total[15m]) > 3`
- **for:** `10m`

## What it means

More than 3 NAV-unavailable occurrences (`vault.nav.unavailable` events,
`app/v1/vaults/nav.py`) were recorded in a 15-minute window, sustained for
10 minutes. Investor-facing NAV reads are degraded -- likely an upstream
pricing/data source outage or a computation failure in the NAV path.

## First steps

1. Check structured logs for `event="vault.nav.unavailable"` to see which
   vault(s)/reason are affected.
2. Check upstream market-data/collector health (`purp_marketplace_refresh_timestamp`,
   collector job logs).
3. If sustained, communicate to investor-facing surfaces that NAV may be
   stale/unavailable.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
