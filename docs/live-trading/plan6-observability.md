# Plan 6A.1 — Observability & SLO Specification

**Status: DESIGN ONLY (§17).** The full observability/SLO specification for the
Plan 6 live-trading topology. Metric names follow the existing `purp_` convention
(`apps/api/app/v1/observability/metrics.py`). Metrics not yet defined are marked
`[proposed]`. No dashboard, alert, or monitoring resource is provisioned here;
this is the input to the Terraform `monitoring`/`alerting`/`logsink` modules
(authored, no apply).

## Cardinality rule (inherited, D4)

Every label is drawn from a **small, finite, pre-declared set** — never a wallet,
agent id, vault id, order id, request id, market symbol, session value, or any
free-form string. Unrecognized values collapse to a bounded catch-all
(`other`/`unknown`). New metrics below must declare bounded label sets before use.

## Redaction requirement (binding — applies to EVERY metric/log/trace below)

**Never** place in a label, log field, or trace attribute:

- VSK / DEK / KEK material or any private-key bytes;
- session tokens, `Authorization` headers, admin/metrics/gateway tokens;
- complete signed transaction payloads or signature material;
- screening details (sanctions-match specifics, counterparty exposure);
- sensitive wallet evidence (raw identity documents, full risk reports).

Signing-rejection *reasons*, screening *results*, and risk *categories* appear
only as **bounded codes** (e.g. `SIGNING_DOMAIN_UNVERIFIED`, `SANCTIONED`,
`PROVIDER_UNAVAILABLE`) — never their underlying evidence. This mirrors the
log-redaction never-log set (`plan6a1-execution-manifest.md`, log-redaction
section) and is enforced by `test_log_redaction_plan6a.py`.

## Alert-recipient roles (placeholders — `BLOCKED_REQUIRED`)

No named human is invented. Recipient roles are placeholders until a named owner
exists: **On-call (primary)**, **Security owner**, **Ops owner**,
**Compliance owner**, **Product owner**, **Launch authority**. Escalation targets
are role placeholders likewise.

---

## Metric specification (full §17 list)

Thresholds below are **proposed starting values** to be tuned against real
testnet-staging baselines (cold-start ~10s is a known input, §1). Runbook
references point to `docs/v1/runbooks/` where an applicable runbook already exists;
`[new runbook]` marks one to be authored in 6B/6D.

### 1. API availability & latency

- Metrics: `purp_http_requests_total{status_class,endpoint_group,error_code}`,
  `purp_http_request_duration_seconds{endpoint_group}` (both exist).
- SLO: 99.9% success (non-5xx) monthly; p95 latency < 800ms (excl. cold start).
- Warning: 5xx rate > 1% over 5m, or p95 > 1.5s.
- Critical: 5xx rate > 5% over 5m, or availability < 99% over 1h.
- Recipient: On-call (primary). Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/elevated-api-5xx.md`.
- Redaction: bounded labels only; no path/id/request-id labels.

### 2. Signer availability & latency

- Metrics: `purp_signer_up` `[proposed]` (gauge),
  `purp_signer_request_duration_seconds{op}` `[proposed]`.
- SLO: signer reachable to authorized callers 99.9%; sign p95 < 1s.
- Warning: unavailability > 1m, or p95 > 2s.
- Critical: unavailability > 5m (control-path risk).
- Recipient: On-call + Security owner. Escalation: Security owner.
- Runbook: `docs/runbooks/signer-outage` (plan3 §9) / `[new runbook]`.
- Redaction: no VSK/DEK/KEK, no signed payloads; `op` bounded.

### 3. Signing-rejection reasons

- Metric: `purp_signing_rejections_total{reason}` `[proposed]`; `reason` bounded
  (`SIGNING_DOMAIN_UNVERIFIED`, `KMS_UNAVAILABLE`, `POLICY_DISABLED`,
  `FENCING_CONFLICT`, `NONCE`, `OTHER`).
- SLO: rejections are expected>0 (fail-closed); watch for spikes/patterns.
- Warning: any `SIGNING_DOMAIN_UNVERIFIED`/`POLICY_DISABLED` in a supposedly-live
  env; rejection rate > 5%.
- Critical: sustained rejection > 25% over 5m (signer effectively down).
- Recipient: On-call + Security owner. Escalation: Security owner.
- Runbook: `docs/runbooks/signing-domain-verification` / `[new runbook]`.
- Redaction: reason is a bounded code only — never the rejected payload/evidence.

### 4. KMS errors

- Metric: `purp_kms_errors_total{op}` `[proposed]` (`encrypt`/`decrypt`).
- SLO: ~0 KMS errors in steady state.
- Warning: any KMS error (unwrap failure ⇒ cannot sign).
- Critical: > 3 KMS errors in 5m (custody/availability incident).
- Recipient: Security owner. Escalation: Security owner + Ops owner.
- Runbook: `docs/runbooks/credential-compromise` / `[new runbook]`.
- Redaction: no key material, no ciphertext, no encryption-context secrets.

### 5. Fencing conflicts

- Metric: `purp_fencing_conflicts_total` `[proposed]`.
- SLO: 0 in steady state (a conflict ⇒ concurrent/stale signer generation).
- Warning: any conflict.
- Critical: > 1 conflict in 5m, or any conflict during live orders.
- Recipient: Security owner + On-call. Escalation: Security owner.
- Runbook: `[new runbook: fencing-conflict]`.
- Redaction: no credential-version internals beyond a bounded conflict code.

### 6. UNKNOWN orders

- Metric: `purp_unknown_orders` `[proposed]` (gauge of orders in UNKNOWN state).
- SLO: UNKNOWN resolves to a definite state quickly; steady-state ~0.
- Warning: any UNKNOWN persisting > reconciliation interval.
- Critical: UNKNOWN persisting > 5m, or count rising.
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/reconciliation-mismatch.md`.
- Redaction: counts only; no order id / wallet in labels.

### 7. Reconciliation lag

- Metric: `purp_reconciliation_lag_seconds` `[proposed]`;
  `purp_reconciliation_mismatch_total` (exists).
- SLO: lag < reconciliation interval; mismatches trend to 0.
- Warning: lag > 2× interval, or mismatch rate rising.
- Critical: lag > 5× interval (state divergence risk).
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/reconciliation.md`.
- Redaction: aggregate only.

### 8. Active exposure

- Metric: `purp_active_exposure` `[proposed]` (bounded gauge; env label only).
- SLO: within configured risk ceilings.
- Warning: exposure > 80% of ceiling.
- Critical: exposure > ceiling (should be impossible if risk engine correct).
- Recipient: On-call + Product owner. Escalation: Ops owner.
- Runbook: `[new runbook: exposure-ceiling]`.
- Redaction: aggregate/bounded only; no per-wallet/agent breakdown in labels.

### 9. Halt latency

- Metric: `purp_halt_latency_seconds` `[proposed]` (halt request → effect).
- SLO: halt takes effect < 5s.
- Warning: > 5s.
- Critical: > 15s (emergency control degraded).
- Recipient: On-call + Security owner. Escalation: Security owner.
- Runbook: `docs/runbooks/platform-wide-halt` / `[new runbook]`.
- Redaction: timing only.

### 10. Incomplete emergency exits

- Metric: `purp_emergency_exit_incomplete` `[proposed]` (gauge/counter).
- SLO: emergency exits complete within ceiling; incomplete ⇒ persists + retries.
- Warning: any `EMERGENCY_EXIT_INCOMPLETE` present.
- Critical: incomplete persisting beyond retry ceiling.
- Recipient: On-call + Security owner. Escalation: Security owner + Ops owner.
- Runbook: `docs/runbooks/emergency-exit-incomplete` / `[new runbook]`.
- Redaction: bounded state code only.

### 11. Stale pricing

- Metric: `purp_pricing_stale` `[proposed]` (gauge) / `purp_pricing_age_seconds`.
- SLO: pricing fresh within threshold; stale ⇒ **fail closed**.
- Warning: age > threshold.
- Critical: stale during active exposure (forces fail-closed halt).
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/market-data-outage.md`.
- Redaction: age/flag only.

### 12. Funding intents

- Metric: `purp_funding_intents_total{state}` `[proposed]`; state bounded
  (`CREATED`,`SUBMITTED`,`CONFIRMED`,`FAILED`,`UNVERIFIED`).
- SLO: intents progress; `UNVERIFIED` ⇒ hard stop (§13).
- Warning: any `FAILED`, or `UNVERIFIED` on a supposedly-verified path.
- Critical: rising `FAILED`, or funding attempted while `CONTRACT_REGISTRY_UNVERIFIED`.
- Recipient: On-call + Compliance owner. Escalation: Ops owner.
- Runbook: `[new runbook: funding-verification]` (§13).
- Redaction: state code only; no calldata/addresses beyond bounded verification refs.

### 13. Chain confirmation

- Metric: `purp_chain_confirmations` `[proposed]` (depth gauge) /
  `purp_chain_reorgs_total`.
- SLO: confirmations reach required depth; reorgs handled.
- Warning: confirmation lag > threshold, or a reorg observed.
- Critical: reorg beyond confirmation depth affecting a funding intent.
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `[new runbook: chain-confirmation]`.
- Redaction: depth/counts only; no tx hashes tied to user identity in labels.

### 14. Lighter settlement

- Metric: `purp_lighter_settlement_total{result}` `[proposed]`;
  `purp_lighter_settlement_lag_seconds`.
- SLO: deposits credit / settle within expected window.
- Warning: settlement lag > threshold, or any `FAILED`.
- Critical: settlement stalled beyond window (funding readiness impact).
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `[new runbook: lighter-settlement]`.
- Redaction: bounded result only.

### 15. Provider failures

- Metric: `purp_provider_failures_total{category,result}` `[proposed]`;
  `category ∈ {eligibility,screening,email,push}`.
- SLO: eligibility/screening outages **fail closed** (safe); email/push
  **degrade visible** (must not block emergency path).
- Warning: any provider failure spike; email/push delivery degraded.
- Critical: eligibility/screening provider down (blocks new eligibility — safe but
  user-impacting); email/push both down (notifications degraded, still visible).
- Recipient: On-call (+ Compliance owner for eligibility/screening). Escalation: Ops owner.
- Runbook: `[new runbook: provider-outage]`.
- Redaction: `category`/`result` bounded codes only; **no screening detail**, no
  provider payloads, no webhook secrets.

### 16. Eligibility expiry

- Metric: `purp_eligibility_expiring` `[proposed]` (gauge of decisions near/at
  expiry) / `purp_eligibility_expired_total`.
- SLO: decisions refreshed before expiry; expired ⇒ **fail closed** (not eligible).
- Warning: decisions expiring within window.
- Critical: eligible actions attempted against expired eligibility (should be
  blocked by fail-closed logic).
- Recipient: Compliance owner + On-call. Escalation: Compliance owner.
- Runbook: `[new runbook: eligibility-expiry]`.
- Redaction: counts + bounded reason code only; never identity evidence.

### 17. Notification delivery

- Metric: `purp_notification_delivery_total{channel,result}` `[proposed]`;
  `channel ∈ {email,push}`, `result ∈ {SENT,RETRYABLE,FAILED}`.
- SLO: incident notifications delivered; **degrade-visible**, never blocks control.
- Warning: `FAILED`/`RETRYABLE` rate elevated.
- Critical: sustained delivery failure (operators may miss alerts — but emergency
  path is unaffected by design).
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `[new runbook: notification-delivery]`.
- Redaction: channel/result bounded; no recipient PII, no message bodies.

### 18. PostgreSQL health

- Metrics: `purp_db_errors_total{op}` (exists), `purp_db_up` `[proposed]`,
  `purp_db_connections_in_use` `[proposed]`.
- SLO: DB reachable 99.95%; connection pool not saturated.
- Warning: error rate > 0.5%, or pool > 80%.
- Critical: DB unreachable > 1m, or pool exhausted.
- Recipient: On-call. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/database-errors.md`.
- Redaction: bounded `op` only; no SQL text, no credentials.

### 19. Migration status

- Metric: `purp_migration_head_matches` `[proposed]` (1 if applied head ==
  expected single Alembic head, else 0).
- SLO: applied head == `live11walletbind01` (or approved successor); single head.
- Warning: mismatch detected post-deploy.
- Critical: multiple heads, or app running against an unexpected head.
- Recipient: On-call + Ops owner. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/database-errors.md` / `[new runbook: migration-drift]`.
- Redaction: head identifier only (non-sensitive); no DSN.

### 20. Backup success

- Metric: `purp_backup_last_success_timestamp` `[proposed]`,
  `purp_backup_failures_total` `[proposed]`.
- SLO: backup/PITR per RPO; last success within backup interval.
- Warning: no success within 1.5× interval.
- Critical: no success within 2× interval, or any restore-drill failure.
- Recipient: Ops owner + On-call. Escalation: Ops owner.
- Runbook: `docs/v1/runbooks/backup-restore.md`.
- Redaction: timestamps/counts only; no backup location secrets.

### 21. Emergency-gateway availability

- Metric: `purp_emergency_gateway_up` `[proposed]` (independent probe),
  `purp_emergency_gateway_request_duration_seconds` `[proposed]`.
- SLO: **independently** available 99.95% — reachable when API/frontend/signer are
  down (rule 3, network-boundaries doc).
- Warning: unavailability > 30s, or probe latency elevated.
- Critical: unavailability > 2m (emergency control path degraded).
- Recipient: On-call + Security owner. Escalation: Security owner + Launch authority.
- Runbook: `docs/runbooks/platform-wide-halt` / `[new runbook: gateway-availability]`.
- Redaction: up/timing only; **never** the gateway token; probed from an
  independent path so a shared-domain API outage does not blind it.

---

## Summary table (SLO + thresholds + recipient + escalation)

| # | Metric area | SLO (proposed) | Warn | Critical | Recipient (role) | Escalation | Fail posture |
|---|---|---|---|---|---|---|---|
| 1 | API avail/latency | 99.9%, p95<800ms | 5xx>1% / p95>1.5s | 5xx>5% / <99%/1h | On-call | Ops | degrade-visible |
| 2 | Signer avail/latency | 99.9%, p95<1s | down>1m / p95>2s | down>5m | On-call+Sec | Security | fail-closed |
| 3 | Signing rejections | spikes watched | unexpected reason / >5% | >25%/5m | On-call+Sec | Security | fail-closed |
| 4 | KMS errors | ~0 | any | >3/5m | Security | Sec+Ops | fail-closed |
| 5 | Fencing conflicts | 0 | any | >1/5m | Sec+On-call | Security | fail-closed |
| 6 | UNKNOWN orders | ~0 | > interval | >5m | On-call | Ops | fail-closed |
| 7 | Reconciliation lag | < interval | >2× | >5× | On-call | Ops | fail-closed |
| 8 | Active exposure | ≤ ceiling | >80% | >ceiling | On-call+Prod | Ops | fail-closed |
| 9 | Halt latency | <5s | >5s | >15s | On-call+Sec | Security | fail-closed |
| 10 | Incomplete exits | complete in ceiling | any incomplete | > retry ceiling | On-call+Sec | Sec+Ops | fail-closed |
| 11 | Stale pricing | fresh | > threshold | stale w/ exposure | On-call | Ops | fail-closed |
| 12 | Funding intents | progress | any FAILED/UNVERIFIED | funding w/ UNVERIFIED | On-call+Comp | Ops | fail-closed |
| 13 | Chain confirmation | reaches depth | lag / reorg | reorg past depth | On-call | Ops | fail-closed |
| 14 | Lighter settlement | in window | lag / FAILED | stalled | On-call | Ops | degrade-visible |
| 15 | Provider failures | elig/screen closed; email/push visible | spike | elig/screen down; email+push down | On-call(+Comp) | Ops | mixed |
| 16 | Eligibility expiry | refreshed pre-expiry | expiring soon | acted-on expired | Comp+On-call | Compliance | fail-closed |
| 17 | Notification delivery | delivered | elevated fail | sustained fail | On-call | Ops | degrade-visible |
| 18 | PostgreSQL health | 99.95% | err>0.5% / pool>80% | down>1m / pool full | On-call | Ops | fail-closed |
| 19 | Migration status | single expected head | mismatch | multi-head | On-call+Ops | Ops | fail-closed |
| 20 | Backup success | per RPO | none 1.5× | none 2× / drill fail | Ops+On-call | Ops | n/a |
| 21 | Gateway availability | 99.95% independent | down>30s | down>2m | On-call+Sec | Sec+Launch | fail-closed |

## Not authorized here

No dashboard, alert policy, log sink, or monitoring resource is created. Metric
names marked `[proposed]` are design commitments to be implemented in code
(6B) and codified in the Terraform `monitoring`/`alerting`/`logsink` modules
(authored, no apply). Thresholds are tuned against real testnet-staging baselines
before enforcement. Named human recipients remain `BLOCKED_REQUIRED`.
