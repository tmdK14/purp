# Plan 6A.1 — Deploy/rollback design + emergency-disable matrix (Groups 13, 19-charter, 20-impl)

Design only. No workflow is executed and no cloud/deploy occurs in 6A.1. The guarded
deploy workflow is authored (not run); real deploys are 6A.2.

## CI deploy + rollback design (Group 20)

- **Workflow (proposed):** `.github/workflows/deploy.yml` — environment-scoped, **manual
  approval gate** (GitHub Environment protection), mainnet-disabled default, **no
  auto-deploy to production**. Jobs: build → verify (both frontend builds + backend suite +
  drift + gate) → deploy-to-testnet-staging (requires approval) → post-deploy health/E2E.
- **Rollback:** one-step redeploy of the previous known-good revision (Railway
  rollback / Cloudflare Pages previous deployment); DB migrations have a documented
  downgrade path per change (never edit an applied migration).
- **Guards:** a `conftest`/CI check FAILS the pipeline if `terraform apply`/`import` appears
  outside the approved 6A.2 gate, or if any `PURP_PAPER_*`/`PURP_SHADOW_MODE_ENABLED`/
  `PURP_ALLOW_MOCK_FALLBACK` is truthy in staging/prod (env-registry finding).
- The existing `.github/workflows/contracts.yml` Railway deploy job is **authored, not
  executed** — 6A.1 keeps it that way; activation is gated.

## Backup / PITR / RPO / RTO (Group 13, design; drill is 6A.2)

- Managed PostgreSQL 16: automated daily backups + WAL for **PITR**; retention `[proposed]`
  ≥ 7 days; **RPO** target ≤ 5 min (WAL), **RTO** target ≤ 60 min.
- Backups encrypted; access via a restricted role; a **backup/restore + PITR drill** to a
  scratch instance (verify `alembic current == live11walletbind01`) is **required before
  6A.2 completion** (Group 25).

## Rollback + emergency-disable matrix (charter §19 — distinct controls; a single global flag is insufficient)

For each control: authoritative owner · storage (where the switch lives) · propagation ·
audit · test · failure behavior · reversal. All `[proposed]`, finalized in 6A.2/6B.

| Control | Owner | Storage | Propagation | Failure behavior | Reversal |
|---|---|---|---|---|---|
| Disable new registrations | Ops | config/flag table | seconds | fail-closed (deny) | re-enable flag |
| Disable new agent creation | Ops | flag | seconds | deny | flag |
| Disable provisioning | Ops | flag | seconds | deny | flag |
| Disable new funding | Ops | flag + registry unverified | seconds | funding UNAVAILABLE | flag |
| Disable activation | Ops | flag | seconds | activation blocked | flag |
| Disable new exposure | Ops+Security | signer policy | seconds | signer refuses new orders | policy |
| **Revoke signer policy** | Security | signer + credential lifecycle | seconds | signer disabled | re-issue (audited) |
| **Disable KMS KEK** | Security | Cloud KMS | seconds | signer cannot unwrap → fail-closed | re-enable key (audited) |
| Disable a provider adapter | Compliance/Ops | flag | seconds | eligibility/screening fail-closed; email/push degrade-visible | flag |
| Platform read-only mode | Ops | flag | seconds | writes blocked; reads + emergency retained | flag |
| **Retained ALWAYS** | — | — | — | **cancellation, emergency exit, reconciliation, withdrawal readiness always work** | — |

**Rehearsal (6B/6D):** disable activation → halt all active agents → revoke signer
credentials → confirm the **independent gateway still functions** — before any launch
package is signed. Emergency halt/exit/reconciliation must remain operational under every
disable above.

## Decisions requiring approval

Flag storage mechanism (config table vs feature-flag service); deploy approval owners;
retention/RPO/RTO targets — all BLOCKED_REQUIRED pending named owners.
