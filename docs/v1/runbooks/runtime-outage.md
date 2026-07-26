# Runbook: Runtime Outage (agent disconnection / stale heartbeat at scale)

Operator procedure for agent-runtime disconnection -- one agent or many losing
their heartbeat within the expected window. The controlling principle: a runtime
that has gone dark cannot be trusted to manage risk, so the system **enforces
close-only** on affected deployments rather than letting a blind runtime keep
opening exposure. The operator's job is to confirm the enforcement, decide
whether to intervene, and recover cleanly.

## What "stale heartbeat" means

A deployed runtime must send heartbeats within its expected window
(`runtime_routes.py` / `runtime_health.py`,
`event="runtime.heartbeat.stale"`). When it stops, monitoring/trading for that
agent is **blind**. This drives the **`RuntimeHeartbeatStale`** alert
(`purp_runtime_heartbeat_stale_agents > 0`, sustained; see
`runtime-heartbeat-stale.md`).

## Close-only enforcement (automatic)

A disconnected runtime is a close-only trigger. The risk-state engine's
`disconnected` source locks the affected vault(s) close-only, so the runtime
chokepoint rejects new `open`/`increase` intents while still permitting
`reduce`/`close` -- exposure can only shrink, never grow, while the runtime is
dark. This is the same monotonic-severity close-only machinery the admin
close-only control uses (`docs/v1/admin-controls.md`, control 5a: `disconnected`
is one of the ranked sources beneath `manual`/`drawdown`). The operator does not
need to trigger this; the job is to **confirm** it is in force and decide on
further action.

## 1. Assess scope

1. Read structured logs for `event="runtime.heartbeat.stale"` to identify the
   affected internal agent/deployment id(s)
   (`runtime-heartbeat-stale.md` first steps).
2. Check `purp_runtime_heartbeats_total{result}` for a drop in
   `result="success"`, and `purp_runtime_heartbeat_stale_agents` for the count
   -- distinguish **one agent** from a **fleet-wide** event.
3. Classify the cause:
   - the **runtime process** itself is down or crash-looping;
   - a **network partition** between the runtime and the API;
   - the **API's heartbeat-processing path** is degraded (in which case many
     agents go stale at once even though the runtimes are fine -- correlate with
     API 5xx, `elevated-api-5xx.md`, and DB health, `database-errors.md`).

A fleet-wide stale spike that coincides with API/DB degradation points at the
**API side**, not at every runtime independently -- fix the API path first.

## 2. Operator options

- **Confirm close-only is enforced** on the affected vault(s) (the
  `disconnected` source). If you want a stronger, operator-owned lock that
  survives a flapping reconnect, set an explicit **manual** close-only -- control
  5a (`purp-admin vault close-only set <vault_id> --reason "..."`). `manual`
  outranks `disconnected`, so it stays in force even if the runtime briefly
  reconnects.
- **Pause the agent** -- control 1
  (`purp-admin agent pause <agent_id> --reason "..."`) -- if you want to stop the
  deployment entirely rather than merely restrict it to close-only. Reversible
  via resume (control 2).
- **Revoke the runtime credential** -- controls 6 / 7
  (`purp-admin key revoke` / `key revoke-all`) **only** if the credential is
  believed compromised or the runtime must be permanently cut off. This is
  **IRREVERSIBLE**; a new credential must be issued for the runtime to
  reconnect. Do not use revocation for a routine transient disconnect.
- For a **fleet-wide** event driven by the API/DB, prefer fixing the shared
  cause over touching every agent; broad freeze (paper-trading disable, control
  9) is available if new risk-taking must be halted platform-wide.

## 3. Recover

1. Restore the runtime process / network path, or fix the API heartbeat path.
2. Confirm heartbeats resume: `event="runtime.heartbeat.stale"` stops firing,
   `purp_runtime_heartbeat_stale_agents` returns to `0`, and
   `purp_runtime_heartbeats_total{result="success"}` recovers.
3. The automatic `disconnected` close-only source clears on its own once
   heartbeats are healthy again. If you set a **manual** close-only in step 2,
   clear it deliberately -- control 5b
   (`purp-admin vault close-only clear <vault_id> --reason "..."`); it releases
   only the manual source and never a stronger concurrent lock.
4. If you paused the agent, resume it -- control 2 -- once you trust the runtime.
5. If a credential was revoked, issue a new one before the runtime can reconnect.

## Related

- `runtime-heartbeat-stale.md` -- the `RuntimeHeartbeatStale` alert and first steps.
- `docs/v1/admin-controls.md` -- pause/resume, close-only set/clear, key revoke.
- `elevated-api-5xx.md`, `database-errors.md` -- API-side causes of fleet-wide staleness.
