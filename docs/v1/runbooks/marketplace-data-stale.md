# Runbook: MarketplaceDataStale

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `MarketplaceDataStale`
- **Severity:** warning
- **Metric:** `purp_marketplace_refresh_timestamp` (gauge, no labels)
- **Expr:** `time() - purp_marketplace_refresh_timestamp > 900`
- **for:** `10m`

## What it means

The marketplace data cache (`job="marketplace_cache"`) has not refreshed in
more than 900 seconds (15 minutes), sustained for 10 minutes. Marketplace
and explore surfaces may be serving stale market/vault-listing data.

## First steps

1. Check structured logs for `job="marketplace_cache"` events for repeated
   failures.
2. Check `purp_job_runs_total{job="marketplace_cache", result="failure"}`
   for a spike.
3. Check upstream data-source availability (collectors) feeding the cache.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
