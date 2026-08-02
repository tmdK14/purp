# Plan 6 — Pre-Execution Report (planning only)

**Status: NOT STARTED.** This is a pre-execution analysis only. No Plan 6 code,
schema, migration, configuration, deployment, or provider onboarding has been
performed. It scopes Plan 6 against the items Plans 3–5 explicitly left blocked or
deferred, defines launch, and enumerates the gates, decisions, and evidence required
before any implementation begins.

Baseline: Plan 5 approved-of-record at `bf58b40`; approved feature head `458912b`;
branch `live-trading/plan-5`; Alembic head `live11walletbind01`. See
`plan5-approval-of-record.md`.

### Work-type legend (used throughout; nothing is "done" from config/fixtures alone)

- **[CODE]** repository code/schema/migration/test work
- **[INFRA]** infrastructure deployment (GCP, DB, DNS, CDN, secrets)
- **[EXT-VERIFY]** external verification against a live third party / chain
- **[PROVIDER]** third-party provider selection + contractual onboarding
- **[LEGAL]** legal / compliance approval
- **[OPS]** operational drill / runbook rehearsal
- **[LAUNCH]** public-launch action

> Rule: an item is **complete only** when its real-world artifact exists and has been
> exercised against the real dependency. Passing configuration-based or fixture-based
> tests is *necessary but not sufficient* and never marks an item complete.

---

## 1. Plan 6 objective and launch definition

**Objective.** Take the fully-built, fail-closed Plan 1–5 system from
"externally-blocked, testnet-only, no real money" to a **safely launchable live
product** by resolving every external gate, deploying the isolated-signer /
emergency infrastructure, onboarding real providers, completing the money-movement
paths (funding, fee collection), hardening production security (CSP, dependencies),
and passing security/legal/compliance/operational qualification.

**Launch definition (all must hold simultaneously):**
- Every `BLOCKED_REQUIRED` gate from Plans 3–5 is externally verified and clears.
- Real USDG funding works end-to-end on the target chain via a verified contract
  registry, proven by an external on-chain deposit that settles to Lighter.
- Isolated signer, emergency controller, and independent emergency gateway are
  deployed, drilled, and independently reachable.
- Mainnet dry-run + launch-qualification pass; rollback/emergency-disable rehearsed.
- Security, legal, compliance, incident-response, and ops-readiness sign-offs recorded.

Until all hold, the product remains testnet-only / externally-blocked.

## 2. Exact repository files and deployables affected (anticipated)

- **[CODE] Backend:** `apps/api/app/v1/live/*` (funding settlement, fee collection,
  activation on verified gates), `apps/api/app/services/*` (signer client, emergency
  controller, contract registry, provider adapters), `apps/api/alembic/versions/*`
  (new migrations past `live11walletbind01`), `openapi/openapi.json`,
  `packages/purp-client/src/generated/schema.ts` (regenerated).
- **[CODE] Frontend:** `apps/app/features/live-agents/funding.tsx` /
  `activation.tsx` (real-gate behavior once registry verified), `apps/app/public/_headers`
  & `apps/web/public/_headers` (production CSP), `apps/{app,web}/package.json`
  (Next/PostCSS upgrade).
- **[INFRA] Deployables:** GCP isolated-signer service, emergency-controller service,
  independent emergency-gateway (separate origin), Cloudflare Pages (both static
  sites), Railway/managed PostgreSQL, secret stores, DNS for the gateway/API/signing
  domains.
- **Non-repo artifacts:** verified contract-registry entry, provider credentials,
  signing-domain proof, legal/compliance documents.

## 3. Remaining BLOCKED_REQUIRED gates inherited from Plans 3–5

1. **[EXT-VERIFY] Signing-domain verification** (Plan 3) — `SIGNING_DOMAIN_VERIFICATION`
   stays `BLOCKED_REQUIRED`; mainnet blocked until the RH Lighter signing domain is
   verified out-of-band.
2. **[EXT-VERIFY] Contract-registry verification** (Plan 4/5) — funding is UNAVAILABLE
   on `CONTRACT_REGISTRY_UNVERIFIED`; no verified USDG deposit entry exists yet.
3. **[EXT-VERIFY] Lighter deposit/collateral boundary** — chain-confirmed → Lighter
   credit → SETTLED path unproven against the real venue.
4. **[PROVIDER] Eligibility + wallet-screening providers** — Plan 4 adapters exist
   (Decision A2 mapping) but no production provider is contracted/connected.
5. **[PROVIDER] Email + push delivery** — verification/dispatch code exists; no
   production email/push provider connected.
6. **[INFRA] Isolated signer availability** — real signer service not deployed;
   readiness fails closed without it.

## 4. External infrastructure and provider work required

- **[INFRA]** Deploy GCP signer + emergency controller + emergency gateway; provision
  managed PostgreSQL; configure secret manager; DNS + TLS for API, gateway, and
  signing domains; Cloudflare Pages projects for both frontends with production env.
- **[EXT-VERIFY]** RH Lighter testnet then mainnet: signing-domain registration,
  protected-order submission, deposit-contract confirmation.
- **[PROVIDER]** Contract + integrate: eligibility, wallet-screening, email, push
  (see §9); each requires credentials, rate/SLA terms, and a real end-to-end call.
- **[LEGAL]** Terms, disclosures, jurisdictional eligibility rules, data-processing
  agreements with each provider.

## 5. GCP signer, emergency-controller, and emergency-gateway deployment plan

- **[INFRA/CODE]** Signer: deploy the isolated-signer service (short-lived child,
  fencing CAS, fail-closed readiness) on GCP with a dedicated service account,
  hardware/software key custody decision, no inbound public exposure, and a health
  contract the readiness aggregator consumes.
- **[INFRA/CODE]** Emergency controller: deploy the halt/emergency-exit/recovery
  controller with least-privilege DB roles; verify it persists incidents and drives
  the emergency-exit loop independently of the main API.
- **[INFRA]** Emergency gateway: deploy on an **independent origin** (separate from
  app/API), exposing only authenticated halt, credential revocation, incident status,
  remaining exposure; prove it functions with the main app offline.
- **[OPS]** Deployment is complete only after a live failover/halt drill against the
  deployed services — not after config or fixture tests.

## 6. PostgreSQL migration verification plan

- **[CODE/INFRA]** From the deployed managed PostgreSQL (not sqlite), run
  `alembic upgrade head` to `live11walletbind01` plus any new Plan 6 heads; verify
  `alembic current == heads`.
- **[CODE]** Prove reversibility on a **PostgreSQL** instance (not just sqlite):
  upgrade → downgrade → re-upgrade for every new migration; verify data-preserving
  behavior and least-privilege role grants.
- **[OPS]** Backup/restore drill and migration dry-run against a production-like
  snapshot before any production migration.

## 7. RH Lighter testnet signing-domain and protected-order verification

- **[EXT-VERIFY]** Register/verify the signing domain on RH Lighter testnet; confirm
  the readiness gate flips from `BLOCKED_REQUIRED` only on real verification.
- **[EXT-VERIFY]** Submit protected orders on testnet through the real signer; confirm
  order acceptance, fencing, and reconciliation against the live venue.
- **[OPS]** Record signed evidence of each testnet interaction; mainnet signing-domain
  verification is a separate, later EXT-VERIFY step.

## 8. Robinhood Chain USDG funding-contract resolution and external deposit verification

- **[EXT-VERIFY]** Resolve the USDG funding-contract addresses (token, spender,
  destination, chain id) and register a **verified** contract-registry entry; funding
  stays fail-closed until this exists.
- **[EXT-VERIFY]** Perform a real external deposit (testnet first) from an external
  wallet using the backend-generated approve+deposit calls; verify chain confirmation
  → Lighter credit → SETTLED, and that the UI shows "Funded" only at SETTLED.
- **[EXT-VERIFY]** Repeat on mainnet only under launch qualification (§12).

## 9. Provider-selection decisions (eligibility, wallet screening, email, push)

Each is a **[PROVIDER]** decision + onboarding, then **[CODE]** adapter wiring, then
**[EXT-VERIFY]** a real call. Decisions requiring approval (§17):
- **Eligibility** provider + jurisdiction ruleset (Decision A2 mapping already coded).
- **Wallet-screening** provider (sanctions/risk) + match-handling policy.
- **Email** delivery provider (deliverability, DKIM/SPF, templates).
- **Push** provider / web-push VAPID custody.
No provider is "integrated" until a real request/response is verified against it.

## 10. Performance-fee collection architecture decision

- **[CODE/LEGAL]** Fee obligations are accrued/read-only today; **collection is
  unimplemented.** Decide the collection rail (on-chain vs off-chain), timing, HWM
  interaction, idempotency + reconciliation model, failure/retry semantics, and audit
  trail. Requires legal review of fee disclosure and a dedicated safety review; must
  never double-charge and must be reversible/auditable.

## 11. Production CSP and dependency-remediation requirements

- **[CODE/INFRA]** Ship a production CSP: environment-aware `connect-src` (API host
  templated per environment), a reviewed `script-src`, `report-uri`/`report-to`
  endpoint, and violation monitoring; roll out report-only → enforce.
- **[CODE]** Remediate the 3 build-time PostCSS advisories
  (`GHSA-qx2v-qp2m-jg93`, `GHSA-6g55-p6wh-862q`, `GHSA-r28c-9q8g-f849`) via the
  `next@16` upgrade as an isolated task with full build + E2E re-verification.

## 12. Mainnet dry-run and launch-qualification process

- **[EXT-VERIFY/OPS]** After all gates clear on testnet: a controlled mainnet dry-run
  with a strict cap — one funded agent, minimal size, real signer, real deposit,
  real halt/emergency-exit exercised — observed end-to-end with reconciliation.
- **[OPS]** Launch-qualification checklist: every gate green against real
  dependencies, monitoring/alerting live, on-call staffed, rollback rehearsed.

## 13. Security, legal, compliance, incident-response, and operational-readiness gates

- **[LEGAL]** Terms/disclosures, fee disclosure, jurisdictional eligibility, provider DPAs.
- **Security:** independent review of signer custody, emergency paths, funding/fee
  money movement, production CSP, secret handling; penetration testing of the
  deployed surfaces.
- **Compliance:** wallet-screening/eligibility policy sign-off; audit-trail review.
- **[OPS]** Incident-response runbook rehearsed; emergency-disable drilled; on-call,
  monitoring, and alerting verified live.

## 14. Exact test and evidence requirements

- **[CODE]** Full backend suite green on PostgreSQL from the Plan 6 head; the two
  baseline public performance-series failures fixed or formally waived.
- **[CODE]** OpenAPI export current; generated-client drift-free + typechecked; both
  frontend builds, unit, Playwright, and axe suites green.
- **[EXT-VERIFY]** Signed evidence artifacts for: signing-domain verification,
  contract-registry entry, external testnet deposit settled, protected-order
  execution, each provider's live call, mainnet dry-run.
- **[OPS]** Drill records for halt, emergency exit, recovery, credential revocation,
  rollback, and emergency-disable — against deployed services, not fixtures.

## 15. Rollback and emergency-disable plan

- **[CODE/INFRA]** A single, tested kill path that disables new-agent activation and
  new funding while leaving emergency halt/exit fully operational; reversible feature
  gating; DB-migration rollback plan per change.
- **[OPS]** Rehearse: disable activation, halt all active agents, revoke signer
  credentials, and confirm the independent gateway still functions — before launch.

## 16. Public-launch criteria

- **[LAUNCH]** All §3 gates cleared and externally verified; §12 dry-run + qualification
  passed; §13 sign-offs recorded; §15 rollback/disable rehearsed; monitoring/on-call
  live; legal/compliance approvals in place. Only then is public launch authorized —
  and it is a distinct, explicit action, never implied by code readiness.

## 17. Decisions requiring your approval (before implementation)

1. Confirm the Plan 6 charter and the in-scope subset + ordering of §1–§16.
2. Signer key-custody model (HSM/KMS/other) and hosting region.
3. Provider selections: eligibility, wallet-screening, email, push (§9).
4. Performance-fee collection rail + policy (§10).
5. Production CSP policy specifics + monitoring destination (§11).
6. Next 16 upgrade timing (§11).
7. Mainnet dry-run scope/caps and go/no-go authority (§12).
8. Legal/compliance owners and required approvals (§13).
9. Launch authority and public-launch date gating (§16).

## 18. Explicit Plan 6 end state

Plan 6 is complete when: every Plan 3–5 `BLOCKED_REQUIRED` gate is externally
verified; the isolated signer + emergency controller + independent gateway are
deployed and drilled; real USDG funding and (if approved) performance-fee collection
work end-to-end with external verification; production CSP + dependency remediation
are shipped; security/legal/compliance/incident-response/ops gates are signed off; the
mainnet dry-run and launch qualification pass; rollback/emergency-disable are
rehearsed; and public launch is explicitly authorized. Nothing in this end state is
satisfied by configuration or fixture-based tests alone.

---

## Explicit stop

Plan 6 implementation has **not** begun and will not begin until this charter and the
§17 decisions are approved. No mainnet transaction will occur; all Plan 3/4/5
external gates remain `BLOCKED_REQUIRED` until externally verified.
