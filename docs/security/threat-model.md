# Live-Trading Threat Model & Release Checklist (Plan 7)

Concise threat model for the non-submitting live-trading product. **No secrets
appear here.** The overarching control is that **order submission is globally
disabled** at every layer, so the highest-impact threats (unauthorized order
placement, fund movement) are structurally unreachable in this phase.

## Trust boundaries
- **Browser ↔ API**: wallet-authenticated owner scope; admin bearer for admin
  reads. No API enables submission, moves funds, registers keys, or signs.
- **API ↔ signer**: signer is private-network only (zero public domains / TCP
  proxies asserted by readiness). Not exercised while submission is disabled.
- **API ↔ venue**: read-only mainnet integration only; the non-submitting
  order-intent adapter has no sign/submit method.
- **API ↔ database**: append-only ledgers (immutability guard); config
  preferences are the only mutable user-writable rows.

## Assets & controls
| Asset | Threat | Control |
|---|---|---|
| Signer key / KMS | exfiltration, misuse | private-network only; no prod key generated; ChangePubKey never registered; emergency stop |
| Owner/agent wallet | unauthorized action | ownership authz on every agent-scoped route; submission disabled |
| Venue API key | unauthorized orders | registration not enabled; submission disabled |
| Proposal/order state | tampering | append-only `TradeProposal`/`ProposalTransition`; deterministic ids; state machine fails closed |
| Risk decisions | bypass | mandatory risk-ALLOW approval gate; no bypass endpoint; append-only `RiskDecision` |
| Audit trail | secret leakage | sanitized events (identity labels + reason codes only); idempotency-key fingerprints, never raw keys |
| Config/env | testnet/staging bleed into prod | `validate_production_config` (production⇔mainnet, testnet/staging URL + phrase + wallet rejection, submission-disabled) + `verify_environment_separation.py` |

## Key invariants (CI-enforced)
- **Submission disabled**: `live_submission_enabled` must be False in production
  (config validation + readiness gate + proposal `SUBMISSION_DISABLED` hard block).
- **No-paper/no-mock** in the active runtime (scan).
- **No secrets** in tracked files (secret scan).
- **Environment separation** (offline qualification script).
- **Migration single-head + OpenAPI drift + full test suite** (contracts.yml).
- **Append-only** audit/ledger (ORM immutability guard + tests).

## Release checklist (read-only; NOT-READY expected pre-launch)
1. `production-ctl production-launch-readiness` → review PASS/FAIL/UNKNOWN;
   UNKNOWN never counts as PASS.
2. `GET /v1/admin/launch-readiness` (DB-backed) and `/v1/admin/platform-risk`.
3. All CI workflows terminal SUCCESS (contracts + PG16 matrices + this security
   workflow).
4. Submission disabled confirmed in every layer.
5. External blocked-required gates (signer/KMS/emergency deployments, verified
   contract registry, deposit functionality, credential registration, legal
   compliance, platform launch gate) remain owner/ops actions and are out of
   scope for this phase.
