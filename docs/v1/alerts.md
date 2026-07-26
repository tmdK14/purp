# Phase 6 WS3 -- Committed Prometheus Alert Rules

This document describes the alert rules committed at
`apps/api/observability/alerts/purp.rules.yml`, validated by
`apps/api/app/tests/test_alert_rules.py`, per the WS3 design spec §D5
(`docs/superpowers/specs/2026-07-25-phase6-ws3-observability-design.md`).

## Honest status

Alert rules are implemented and locally validated (structural + metric-name
checks, since `promtool` is not present on this machine's `PATH` -- see
"Validation" below for the exact fallback used and how it upgrades
automatically to `promtool check rules` when available). No
Prometheus/Alertmanager scraper or paging integration was exercised; no
external delivery, evaluation, or production alerting is claimed.

## Validation

`apps/api/app/tests/test_alert_rules.py` runs one of two paths:

1. **`promtool check rules <file>`** -- runs and is asserted to exit 0 if
   `promtool` is found on `PATH`. In this environment, `promtool` is **not**
   installed, so this test is skipped (not run, not claimed as passing).
2. **Structural + metric-name validator** (always runs, regardless of
   `promtool` availability):
   - The file is valid YAML with a `groups[].rules[]` shape.
   - Every rule has a non-empty `alert`, `expr`, `for`, and
     `labels.severity` in `{warning, critical}`.
   - Every rule has non-empty `annotations.summary`,
     `annotations.description`, and `annotations.runbook_url` (the latter
     pointing under `docs/v1/`).
   - Every rule has a stable dedup grouping beyond bare `alertname` -- either
     a static bounded `labels.*` key (e.g. `component`) or a PromQL label
     selector / `by (...)` grouping that preserves a bounded metric label
     (e.g. `job=`, `by (endpoint_group)`).
   - Every `purp_*` token referenced in every rule's `expr` is cross-checked
     against the real, live Prometheus registry built from
     `app/v1/observability/metrics.py` (every collector is exercised with at
     least one observation so every exposed sample name, including the
     `_total` suffix Prometheus client appends to counters, is captured) --
     no metric name in this file is invented or hand-typed without that
     check.
   - `ElevatedApi5xx` is confirmed split into a warning rule and a stricter
     critical rule (different, ordered thresholds).
   - All 10 rule blocks (9 alerts, with `ElevatedApi5xx` split in two) are
     confirmed present by name.

Command: `cd apps/api && python -m pytest -q app/tests/test_alert_rules.py`

## Alert table

| Alert | Severity | Metric / threshold | `for:` | Dedup labels | Runbook |
|---|---|---|---|---|---|
| AccountingInvariantFailure | critical | `increase(purp_accounting_invariant_failures_total[5m]) > 0` | 0m | `alertname` + `component=accounting` | `docs/v1/runbooks/accounting-invariant-failure.md` |
| ReconciliationMismatch | critical | `increase(purp_reconciliation_mismatch_total[10m]) > 0` | 0m | `alertname` + `component=accounting` | `docs/v1/runbooks/reconciliation-mismatch.md` |
| NavUnavailableElevated | warning | `increase(purp_nav_unavailable_total[15m]) > 3` | 10m | `alertname` + `component=vaults` | `docs/v1/runbooks/nav-unavailable-elevated.md` |
| VaultAccountingJobDelayed | warning | `time() - purp_job_last_success_timestamp{job="vault_accounting"} > 5400` | 10m | `alertname` + `job=vault_accounting` (+ `component=vaults`) | `docs/v1/runbooks/vault-accounting-job-delayed.md` |
| RuntimeHeartbeatStale | warning | `purp_runtime_heartbeat_stale_agents > 0` | 5m | `alertname` + `component=runtime` | `docs/v1/runbooks/runtime-heartbeat-stale.md` |
| ElevatedApi5xxWarning | warning | `sum by (endpoint_group) (rate(purp_http_requests_total{status_class="5xx"}[5m])) / sum by (endpoint_group) (rate(purp_http_requests_total[5m])) > 0.02` | 5m | `alertname` + `endpoint_group` (+ `component=api`) | `docs/v1/runbooks/elevated-api-5xx.md` |
| ElevatedApi5xxCritical | critical | same shape, `> 0.05` | 5m | `alertname` + `endpoint_group` (+ `component=api`) | `docs/v1/runbooks/elevated-api-5xx.md` |
| MarketplaceDataStale | warning | `time() - purp_marketplace_refresh_timestamp > 900` | 10m | `alertname` + `component=marketplace` | `docs/v1/runbooks/marketplace-data-stale.md` |
| RepeatedAdminAuthFailures | warning | `increase(purp_admin_auth_failures_total[10m]) > 10` | 0m | `alertname` + `principal_type` (+ `component=auth`) | `docs/v1/runbooks/repeated-admin-auth-failures.md` |
| DatabaseErrors | critical | `increase(purp_db_errors_total[5m]) > 0` | 5m | `alertname` + `op` (+ `component=database`) | `docs/v1/runbooks/database-errors.md` |

All metric names above are the exact names registered in
`app/v1/observability/metrics.py` (no invented metrics); label names used in
`expr` selectors (`job`, `status_class`, `endpoint_group`) are the exact
bounded label names on those metrics per the D4 cardinality budget.

## Dedup design note

Every rule's dedup grouping is either:

- A **static, bounded `component` label** added in the rules file itself
  (e.g. `component: accounting`) for alerts on unlabeled metrics
  (`purp_accounting_invariant_failures_total`,
  `purp_reconciliation_mismatch_total`, `purp_nav_unavailable_total`,
  `purp_runtime_heartbeat_stale_agents`, `purp_marketplace_refresh_timestamp`),
  so repeated firings of the same alert always carry the same
  `alertname` + `component` pair, or
- A **bounded metric label preserved through the PromQL expression** -- a
  label selector (`{job="vault_accounting"}`) or an explicit
  `by (endpoint_group)` grouping -- for alerts whose underlying metric
  already carries a D4-bounded label.

Because every candidate label (`component`, `job`, `endpoint_group`,
`principal_type`, `op`) is drawn from a small, finite, pre-declared set, this
grouping can never grow an unbounded number of distinct alert instances.

## Runbook stubs

All nine `docs/v1/runbooks/*.md` files referenced above are **new stubs**
created alongside this task (no pre-existing runbooks directory existed).
Each stub documents the alert's meaning and first investigation steps but
has not been exercised against a real incident; they are placeholders for
future on-call content, not verified operational procedures.

## Not claimed

- No Prometheus server has scraped this rules file.
- No Alertmanager instance has evaluated, grouped, or routed these alerts.
- No paging/notification channel (PagerDuty, Slack, email, etc.) has been
  configured or exercised.
- Thresholds are design-time estimates (per the WS3 spec §D5 "indicative"
  rule set); they have not been tuned against production traffic.
