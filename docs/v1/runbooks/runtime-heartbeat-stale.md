# Runbook: RuntimeHeartbeatStale

**Status:** stub -- placeholder created alongside the WS3 Task 7 alert rules.
Not exercised against a live incident. No Prometheus/Alertmanager/pager
delivery is wired to this alert (see `docs/v1/alerts.md`).

## Alert

- **Name:** `RuntimeHeartbeatStale`
- **Severity:** warning
- **Metric:** `purp_runtime_heartbeat_stale_agents` (gauge, no labels)
- **Expr:** `purp_runtime_heartbeat_stale_agents > 0`
- **for:** `5m`

## What it means

At least one deployed agent runtime has stopped sending heartbeats within
its expected window (`runtime_routes.py`/`runtime_health.py`,
`event="runtime.heartbeat.stale"`). Trading/monitoring for the affected
agent(s) may be blind.

## First steps

1. Check structured logs for `event="runtime.heartbeat.stale"` to identify
   the affected internal agent/deployment id.
2. Check `purp_runtime_heartbeats_total{result}` for a drop in `result="success"`.
3. Confirm whether the runtime process itself is down, network-partitioned,
   or the API's heartbeat-processing path is the one that's degraded.

## Follow-up

Fill in concrete remediation steps and known root causes as real incidents
are handled; this stub intentionally does not invent them in advance.
