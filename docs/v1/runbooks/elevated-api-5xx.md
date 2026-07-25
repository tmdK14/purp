# Runbook: ElevatedApi5xx (Warning + Critical)

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to these alerts (see `docs/v1/alerts.md`).

## Alerts

- **`ElevatedApi5xxWarning`** -- severity warning, `for: 5m`
- **`ElevatedApi5xxCritical`** -- severity critical, `for: 5m`

Both share the same PromQL shape, grouped `by (endpoint_group)`:

```
sum by (endpoint_group) (rate(purp_http_requests_total{status_class="5xx"}[5m]))
  /
sum by (endpoint_group) (rate(purp_http_requests_total[5m]))
```

- Warning threshold: `> 0.02` (2%)
- Critical threshold: `> 0.05` (5%)

## What it means

The proportion of HTTP 5xx responses for a given bounded `endpoint_group`
(`runtime`, `auth`, `admin`, `explore`, `investor`, `agents`, `vaults`,
`jobs`, `developers`, `sse`, `other`) has crossed the warning or critical
threshold, sustained for 5 minutes.

## First steps

1. Identify which `endpoint_group` is affected from the firing series'
   label.
2. Check structured logs for `event="http.request"` entries with
   `severity=ERROR` in that group/window, and any `error_code` clustering.
3. Check for a recent deploy, dependency outage (DB, upstream market data),
   or a specific failing route within that group.
4. If `ElevatedApi5xxCritical` is firing, treat as a live incident --
   escalate immediately.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
