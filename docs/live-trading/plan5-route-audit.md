# Plan 5 — Authoritative Route Audit (`/v1/live`)

57 operations across six routers. Every agent-scoped route authorizes through the
single `authorize_agent` service (owner from `LiveAgentOwnershipBinding`,
subaccount from `LiveAgentSubaccountBinding`; client-supplied subaccount rejected;
cross-owner → `AGENT_ACCESS_DENIED`; unknown → `AGENT_NOT_FOUND`). All money is a
canonical decimal string; no ORM model, signer/KMS/wrapped-credential/fencing/
raw-venue-payload field is ever returned (verified by `test_route_inventory` + the
OpenAPI forbidden-schema scan).

## Reads — projection service · authoritative source · notes
| Route(s) | Source | Notes |
|---|---|---|
| `GET /agents`, `/agents/{id}` | `LiveAgent` + ownership bindings + readiness aggregator | owned-only; state = lifecycle/readiness/display |
| `/agents/{id}/readiness` | `aggregate_readiness` over real records | 6-status blockers; external gates BLOCKED without evidence; snapshot_version |
| `/positions`,`/balances`,`/orders`,`/fills` | `models/execution.py` snapshots | authoritative; unrealized PnL flagged indicative |
| `/incidents`,`/incidents/reconciliation`,`/orders/unknown` | `ReconciliationIncident`,`VenueOrder` | UNKNOWN presented as unknown, never FAILED |
| `/timeline` | execution/incident/halt rows, time-ordered | UNKNOWN flagged `unknown_execution` |
| `/emergency-status`,`/recovery`,`/halt/progress` | `EmergencyExitAttempt`,`RecoveryObservation`,halt profiles | never HALTED while exposure remains; 5-min stability |
| `/credentials/revocation` | `CredentialLifecycleEvent` latest | REVOCATION_PENDING only; no credential material |
| `/withdrawal-readiness` | `evaluate_withdrawal_readiness` | typed per-condition reasons; fail-safe fee policy |
| `/funding/intents*`,`/funding/reconciliation` | `DepositIntent`,`DepositReconciliation` | settled only on state==SETTLED |
| `/creation-fee`,`/refund-obligations` | `CreationFeeEvent`,`RefundObligation` (agent-scoped) | live_ready always false; OWED ≠ REFUNDED |
| `/fee-obligations` | `FeeEvent` | ACCRUED_UNPAID obligations |
| `/strategy-versions`,`/mandates`,`/effective-risk`,`/provisioning`,`/backtests*` | `AgentVersion`,`RiskMandateVersion`,`EffectiveRiskAuthorization`,bindings,`LiveBacktest` | approved vs effective vs additional-awaiting; backtests labeled historical/non-predictive |
| `/eligibility`,`/email-readiness`,`/notification-readiness`,`/notifications`,`/push-subscriptions` | compliance + notification services | fail-closed defaults |

No read route derives an authoritative financial value in the router; each reads
the authoritative source table/service. Reconciliation freshness and version refs
are surfaced where applicable.

## Commands — domain service · ownership · idempotency scope · external-gate behavior
Every mutating route requires `Idempotency-Key` and runs through `run_idempotent`
(scope binds user+operation+agent+environment+content-hash; states IN_PROGRESS/
COMPLETED/FAILED_FINAL/FAILED_RETRYABLE). All are owner-scoped via
`live_agent_context` (or `require_user` for user-scoped comms).

| Command | Domain service | External-gate behavior |
|---|---|---|
| create draft | `LiveAgent` + `bind_owner` | none |
| strategy-version create/activate | `AgentVersion` (immutable) + pointer | next-cycle activation |
| backtest create/get | `LiveBacktest` | historical-only, non-predictive |
| mandate create | `RiskMandateVersion` (immutable) | approved ≠ deployed |
| risk-authorization | `EffectiveRiskAuthorization` | two-step deploy; reduction immediate |
| provisioning | `bind_subaccount` | **never activates a signer policy** |
| funding intent | `create_deposit_intent` | **fail-closed** `CONTRACT_REGISTRY_UNVERIFIED` |
| deposit track/cancel | `ChainTransaction`/state | conflict/expiry typed errors |
| creation-fee create/track | `open_fee_intent`/`advance_step` (agent-scoped) | cross-agent rejected |
| activation | readiness aggregator gate | **always readiness-blocked** while gates unmet; **no override**; binds snapshot |
| halt | records request intent | available regardless of state; execution runs in the (un-deployed) Plan 3 emergency controller |
| recovery | records request intent (`RecoveryDecision`) | manual-only for security classes; **never locally resumes** |
| credential revocation / ack | appends `CredentialLifecycleEvent` REVOCATION_PENDING | **never REVOKED** pre-venue-confirmation |
| eligibility refresh | fail-closed provider | never APPROVED in production |
| email verify request/confirm | `issue_verification`/`verify` | hashed tokens |
| push register/test/revoke | push service | ready only when TESTED |
| mark notification read | `NotificationEvent` status | dedup preserved |

### Placeholder-success assessment
No command returns a **reachable fake success**:
- **activation** — the success branch is unreachable while any readiness gate is
  unmet; `_satisfied_gates` never includes the Plan 3 signer/credential/external
  gates, so activation is always `MAINNET_BLOCKED`/`READINESS_BLOCKED`. There is
  no admin/flag/dev override.
- **halt / recovery / credential-revocation** — these **record genuine request
  intent** (and, for recovery/revocation, an authoritative lifecycle/decision
  row). Their *execution* (bounded flatten, quorum, 9-step revocation) runs in the
  isolated Plan 3 emergency-controller/signer services, which are **not deployed**
  (BLOCKED_REQUIRED). This is a correctly-gated request-recording, not fake
  success. The dependency on the un-deployed Plan 3 infrastructure is disclosed.

## Duplicate-route resolution
A method+path scan found **no duplicate operations** — each command has exactly
one canonical public route. `create_funding_intent` and `halt` live in the
commands router while their sibling reads live in the funding/emergency routers;
these are distinct method+path pairs (not duplicates). No compatibility aliases
exist.

## Trust boundary
No browser-supplied value is trusted as authoritative: `user_id` is resolved from
the wallet session, `subaccount_index` from the binding (a conflicting client
value is rejected), and `environment` from the agent. No `float(` appears in any
money path; no TODO/FIXME in Plan 5 code.
