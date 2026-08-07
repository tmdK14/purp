# Live-Trading Incident Runbooks (Plan 7)

Concise operator runbooks for the live-trading program. **No secrets appear in
this document. No real-money recovery actions are described** — while submission
is disabled, no order/deposit/withdrawal can occur, so recovery here is limited
to read-only diagnosis, containment, and evidence collection. Any real-money
action is a separately-approved, out-of-band procedure and is intentionally NOT
documented here.

General principles for every incident:
- **Fail closed first.** Prefer halting/containment over any action that could
  change state. Submission is globally disabled; keep it that way.
- **Read-only diagnosis.** Use `production-ctl production-readiness` and
  `production-ctl production-launch-readiness`, `GET /v1/admin/launch-readiness`,
  `GET /v1/admin/platform-risk`, `GET /v1/admin/risk/status`,
  `GET /v1/admin/reconciliation/runs`, and the audit log.
- **Evidence before change.** Capture the sanitized audit trail and the relevant
  read snapshots before any operator action (see "Evidence collection").
- **Never print or paste a secret, key, token, or signature.**

---

## Signer compromise (suspected)
1. Contain: activate the production emergency stop (durable env switch
   `PURP_EMERGENCY_STOP_ENABLED`, armed via `production-ctl
   activate-production-emergency-stop --approve --confirm-phrase …`). This blocks
   new commands and autonomous submit paths while preserving read-only
   reconciliation.
2. Diagnose read-only: confirm `signer_reachable_private`, `signer_public_domains_zero`,
   `signer_tcp_proxies_zero` on the readiness report; review signer decision/audit
   records.
3. Do **not** rotate keys or touch KMS from this runbook — that is an out-of-band,
   approved custody procedure (see `docs/live-trading/signer-custody-runbook.md`).
4. Keep submission disabled. Collect evidence.

## Wallet compromise (owner/agent wallet, suspected)
1. Contain: emergency stop; freeze new proposals/approvals for affected agents.
2. Diagnose: review ownership bindings (`/v1/admin/wallets`), recent proposals
   and approvals (`/v1/admin/proposals`, audit events).
3. No fund movement is possible (submission disabled); no on-chain recovery is
   performed from this runbook.

## API-key compromise (venue API key / ChangePubKey slot, suspected)
1. Contain: emergency stop. API-key registration is not enabled in this phase;
   there is no live key to rotate here.
2. Diagnose: confirm `registration_status` and `api_key_index` gates; review
   credential lifecycle audit records.
3. Escalate to the approved credential-revocation procedure out-of-band.

## Database compromise (suspected)
1. Contain: emergency stop; treat all reads as potentially tainted.
2. Diagnose: verify migration head (`alembic check`), audit-event integrity
   (append-only guard), and reconciliation health.
3. Restore from a trusted backup via the approved DBA procedure (out-of-band).
   Do not mutate append-only ledgers to "fix" state — write compensating records.

## Stale reconciliation
1. Diagnose: `GET /v1/admin/reconciliation/runs` and `/v1/admin/platform-risk`
   (`stale_reconciliations`). The risk engine already treats STALE/HALTED health
   as a HALT input.
2. Action: ensure the reconciliation worker is running (heartbeat below); no
   blind state correction — UNKNOWN stays UNKNOWN until the venue proves state.

## Duplicate / unknown order
1. Diagnose: `/v1/admin/risk/status` (`unknown_proposals`), proposal history.
2. Action: unknown proposals are preserved as UNKNOWN and reconciled read-only;
   never blind-retry a submit (submission is disabled regardless).

## Market-data outage
1. Diagnose: `market_metadata_fresh` / `market_data` freshness on readiness and
   platform-risk. Strategy evaluation records NO_DATA/STALE runs rather than
   trading on stale data.
2. Action: no action changes state; wait for the data source to recover; the risk
   engine gates on freshness where configured.

## Worker outage (reconciliation worker)
1. Diagnose: `GET /v1/admin/reconciliation/runs` health + worker heartbeat age
   (`/v1/live/agents/{id}/reconciliation/health`). `platform-risk.stale_workers`
   counts ERROR heartbeats.
2. Action: restart the worker (it is bounded, jittered, restart-safe, and
   emergency-stop-compatible). No submission occurs.

## Emergency-stop activation
1. Arm via `production-ctl activate-production-emergency-stop` (operator-gated,
   sanitized audit event). The durable switch is `PURP_EMERGENCY_STOP_ENABLED`.
2. Verify with `production-ctl production-emergency-stop-status`. Clearing is a
   planned, gated procedure (`clear-production-emergency-stop-plan`), never an ad
   hoc flip.

## Failed deployment
1. Do not enable `PURP_ENABLE_DEPLOY` (it does not exist; deploy is authored-not-
   executed). No production deploy is performed in this program.
2. Diagnose build provenance gate; if a bad image shipped to a non-production
   environment, roll back (below).

## Rollback
1. Prefer redeploying the last known-good image/commit in the relevant
   non-production environment.
2. Database: forward-fix with a new migration or restore from backup; never
   hand-edit append-only tables. Confirm `alembic check` single-head after.

## Incident evidence collection
1. Capture (read-only): `production-ctl production-launch-readiness` output,
   `/v1/admin/launch-readiness`, `/v1/admin/platform-risk`, `/v1/admin/risk/status`,
   relevant `/v1/admin/reconciliation/runs`, and the sanitized audit events for
   the affected resource ids and time window.
2. Record actor identity labels and reason codes only — **never** tokens, keys,
   signatures, or admin secrets (the audit trail is already sanitized).
3. Preserve immutability: evidence is read; do not mutate ledgers.
