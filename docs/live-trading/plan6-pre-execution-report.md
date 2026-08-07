# Plan 6 — Charter (approved) + Pre-Execution Report

> **LEAN EXECUTION MODE (see `plan6-lean-execution-mode.md`) supersedes this document's organizational/process gates.** Named-owner requirements, approvals, sign-offs, two-person approval, approval-of-record, stage pauses, and provider-comparison prerequisites are NON-BLOCKING. Only technical dependencies (access/credentials/official protocol facts/failing build-test-deploy-signature-safety) may block development.


**Charter status: APPROVED (6A → 6B → 6C → 6D ordering).** Implementation of any
stage is **not** approved by this document. Planning only — no Plan 6 code, schema,
migration, configuration, provider adapter, infrastructure, Terraform apply, cloud
resource, secret, DNS entry, or database has been created or changed.

Baseline: Plan 5 approved-of-record `bf58b40`; feature head `458912b`; branch
`live-trading/plan-5`; Alembic head `live11walletbind01`.

### Work-type legend (nothing is "complete" from config/fixture tests alone)

`[CODE]` · `[INFRA]` · `[EXT-VERIFY]` · `[PROVIDER]` · `[LEGAL]` · `[OPS]` · `[LAUNCH]`.

> **Completion rule.** An item is complete only when its real-world artifact exists and
> has been exercised against the real dependency. Configuration-based or fixture-based
> tests are necessary but never sufficient.

---

## 0. Approved decisions (recorded)

1. Plan 6 ends at **testnet-qualified production readiness**.
2. **Plan 7** owns all mainnet transactions, mainnet-canary activity, and public launch.
3. **Performance-fee collection remains deferred**; all obligations remain `ACCRUED_UNPAID`
   (no transfer/debit/allowance/settlement/collection adapter; no signer transfer
   capability; no frontend implies collection).
4. Plan 6 stages execute **sequentially**: 6A approved-of-record before 6B; 6B before 6C;
   6C before 6D.
5. Each stage branch **starts from the approved head of the preceding stage**.
6. **Terraform** is the approved IaC tool.
7. Terraform may be **authored and validated** in 6A, but **no `apply`** until the proposed
   plan + resource inventory receive explicit approval.
8. **PostgreSQL 16** is the approved target database version.
9. The PostgreSQL **hosting vendor and region remain unapproved** pending evidence.
10. The **Next/PostCSS remediation** stays isolated from signer/emergency-infra changes.
11. A **two-person approval rule** is required for future Plan 7 mainnet enablement.
12. **Unapproved pending evidence:** provider selection, GCP region, final signer-custody
    architecture, CSP reporting destination, Plan 7 canary caps.

---

## 1. Current-state evidence and exact repository map

Paths verified by inspection at `bf58b40`. **Deployment status uses six distinct values**
(Correction 1): *code exists · deployment configuration exists · deployment previously
reported · externally verified currently deployed · externally verified healthy · not
deployed.* **A public HTTP 200 supports only "externally verified reachable"** — it does
NOT by itself prove deployment revision, commit, environment, database, migration head,
secrets, or private-service health (Correction/audit item 13). Live checks below are
recorded as timestamped reachability observations run at report time.

### 1.1 Deployables

| Deployable | Source path (exists) | Build | Test | Runtime | Hosting target | Ingress | DB | Secrets | Health/Readiness | **Deployment status (with evidence)** |
|---|---|---|---|---|---|---|---|---|---|---|
| Consumer API | `apps/api` | Render `pip install -r requirements.txt`; Railway `apps/api/Dockerfile` | `pytest` | `uvicorn app.main:app` | Railway (`railway.toml`) `purp-api-production.up.railway.app`; Render blueprint (`render.yaml`, sqlite/demo) | public | PostgreSQL (`DATABASE_URL`) / sqlite (Render) | env-injected | `GET /health`, `/health/venues` | **externally verified reachable (timestamped observation only)** — at report time `GET /health` → 200 `{"status":"ok","service":"purp.win"}` after ~10s (cold-start; first probe timed out at 12s). **A public 200 is a reachability observation only** — it does NOT prove the running revision, commit, environment, database, migration head, secrets, or private-service health. The ~10s cold-start is recorded as an **observability/SLO input** (§17), not dismissed. Running commit + provider deployment ID/revision to be captured in 6A Group 1. |
| API worker | `apps/api` (`Dockerfile.worker`, `railway.worker.toml`) | `Dockerfile.worker` | `apps/api` suite | `python start_worker.py` | Railway worker | private | PostgreSQL | env-injected | n/a | **deployment configuration exists · deployment previously reported** — not externally verified (private; no current provider evidence). |
| Agent app (Launchpad) | `apps/app` | `npm run build` | `vitest` (52), `playwright` (17) | static | Cloudflare Pages `purp-app` (`wrangler.toml`) → app.purp.win | public | none | none | n/a | **externally verified reachable (timestamped)** — `https://app.purp.win/` → 200 at report time (reachability only; **served commit/revision NOT confirmed**). |
| Marketing/market site | `apps/web` | `npm run build` (also `apps/web/Dockerfile`) | `vitest` (20) | static | Cloudflare Pages `purp-win` (`wrangler.toml`) → purp.win / purp-win.pages.dev | public | none | none | n/a | **externally verified reachable (timestamped)** — `https://purp.win/` → 200, `https://purp-win.pages.dev/` → 200 at report time (reachability only; served commit not confirmed). |
| Isolated signer | `services/signer` (`app/{entrypoint,main,child,kms,envelope,venue_signer}.py`, `Dockerfile`, `db_roles.sql`, `tests/`) | `Dockerfile` (uid 10001) | `pytest` | `python -m app.entrypoint` (mTLS-private + short-lived child) | GCP (documented in `plan3-gcp-deployment.md`, **not codified as IaC, not executed**) | private (mTLS) | dedicated `StateProvider` | GCP KMS `PURP_SIGNER_KMS_KEY`; fail-closed default | quorum | **code exists · deployment configuration exists (Dockerfile) · NOT deployed** (no wired target; GCP prose not executed). |
| Emergency controller | `services/emergency-controller` (`app/{entrypoint,health_quorum,runner}.py`, `Dockerfile`, `tests/`) | `Dockerfile` (uid 10002) | `pytest` | `python -m app.entrypoint` (control loop; holds no credential) | GCP (documented, not executed) | private | least-priv role | none | `health_quorum` | **code exists · deployment configuration exists · NOT deployed.** |
| Emergency gateway | `services/emergency-gateway` (`app/{entrypoint,gateway,cli}.py`, `Dockerfile`, `tests/`) | `Dockerfile` (uid 10003) | `pytest` | `python -m app.entrypoint` (IAP/authenticated LB; closed 4-op; holds no credential) | GCP **independent origin** (documented, not executed); frontend links via `NEXT_PUBLIC_EMERGENCY_GATEWAY_URL` | authenticated public | via controller | `PURP_EMERGENCY_GATEWAY_TOKEN` | — | **code exists · deployment configuration exists · NOT deployed.** |

> **6A A-group 1** must perform a full deployment inventory (provider deployment ID,
> revision, timestamp, live public result, authenticated private status, environment +
> commit hash) before any infrastructure change. No deployable is asserted "healthy"
> here beyond what a current probe proved.

### 1.2 Shared packages (not independently deployable)

- `packages/purp_trading_core` — shared trading core; imported by `apps/api` + all `services/*`.
- `packages/purp-client` — generated TS client (`npm run generate`, `check:drift`, `typecheck`).
- `packages/shared` — `constants.ts`.

### 1.3 Contract gen, migrations, deployment & CI (exist today)

- **OpenAPI:** `scripts/export_openapi.py --check`; `openapi/openapi.json` + `openapi.yaml`; regenerates `packages/purp-client/src/generated/schema.ts`.
- **Alembic:** `apps/api/alembic/`, head `live11walletbind01`.
- **Deployment files:** `apps/api/{Dockerfile,Dockerfile.worker,railway.toml,railway.worker.toml}`; `apps/web/{Dockerfile,wrangler.toml}`; `apps/app/wrangler.toml`; `render.yaml`; `docker-compose.yml` (TimescaleDB pg16 + api + web); `services/*/Dockerfile`; `apps/{app,web}/public/_headers`; `apps/web/public/_redirects`.
- **CI:** `.github/workflows/contracts.yml` — PostgreSQL `alembic upgrade head && alembic check`, `export_openapi.py --check`, `verify_live_sdk.py`, `postgres_release_gate.py`, `redis_release_gate.py`, `pytest -q`; **Railway deploy job AUTHORED, NOT EXECUTED.** Only workflow.
- **IaC:** **NONE.** GCP topology is prose (`plan3-gcp-deployment.md`, "not executed"); signer/KMS analysis in `plan3-signer-kms-report.md`; Lighter facts in `lighter-api-contract.md`, `lighter-robinhood-verification.md`.
- **Secrets/env:** no consolidated registry doc yet — **6A A-group 2 authors one.**

> Future paths are marked `[proposed]` and are NOT represented as existing.

## 2. Scope exclusions (Plan 6)

No mainnet transaction; no mainnet-funded agent; no public launch; no unrestricted
production activation; no performance-fee collection (obligations stay `ACCRUED_UNPAID`;
no transfer/allowance/settlement/collection adapter, no signer transfer capability, no
frontend implying collection). Plan 7 owns mainnet canary, real-money qualification,
go/no-go, staged launch, post-launch rollback. The 20 USDG **creation-fee** workflow
stays in scope only to qualify its externally-verified **testnet** behavior.

## 3. Plan 6A — split into 6A.1 (design) and 6A.2 (gated provisioning)

Correction 4 splits 6A into two approval boundaries. The **detailed task-level plan is in
`plan6a-implementation-plan.md`**; this section is the boundary summary.

### 3.1 Plan 6A.1 — Design and validated infrastructure plan (no apply)

May include: exact resource inventory; Terraform modules; state-backend design;
provider/version locks; environment structure; IAM policies; network plan; database plan;
deployment-pipeline design; compute-platform comparison; DB-host comparison;
signer-custody threat model; region-evidence collection; provider candidate matrices;
observability/SLO specs; CSP report-only→enforce plan (authored); `terraform fmt`,
`terraform validate`, static security checks, and **non-destructive `terraform plan`**.
**May NOT include:** `terraform apply`; cloud resource creation; secret creation; DNS
changes; database provisioning; deployment.
**6A.1 end state:** a reviewed Terraform **plan** + cost/security evidence + all design
matrices. *No cloud resource exists.*

### 3.2 Plan 6A.2 — Controlled testnet-staging provisioning (separate approval)

Begins only after 6A.1's Terraform plan + resource inventory are explicitly approved. May
include the controlled `apply` of the approved plan and verification of the resulting
testnet-staging environment (managed PostgreSQL, IAM, secrets, observability, deploy/
rollback pipelines, enforced CSP in staging), plus the backup/restore + PITR drill.
**6A.2 end state:** a production-like **testnet-staging** environment exists and is
verified. **No signer-backed trading, no external deposit.**

The **Plan 6A approval-of-record** occurs only after **both** 6A.1 and 6A.2 complete.

## 4–6. Plan 6B / 6C / 6D (unchanged from approved charter)

- **6B** (Signer + emergency infra): compatibility proof (§11), KMS/HSM per outcome,
  private signer + controller + independent gateway deployment, service-to-service auth,
  fencing/revocation validation (15 scenarios), deployed emergency drills. End: testnet
  signer + emergency stack deployed and drilled.
- **6C** (External testnet verification): signing-domain verification, protected testnet
  orders + reconciliation, verified USDG registry, real external testnet deposit → Lighter
  settlement, provider onboarding + live calls, eligibility/screening/email/push
  verification — subject to the **§13 funding hard stop**. End: external testnet gates
  backed by real evidence; no mainnet tx.
- **6D** (Mainnet readiness qualification): independent deployed-system security
  assessment; legal/compliance approvals; runbooks + rehearsals; **CSP production
  review/sign-off (not re-implementation, §15)**; dependency disposition; monitoring/on-call;
  Plan 7 canary runbook (prepared, not executed); go/no-go authority matrix. End: signed
  launch-readiness package for Plan 7; mainnet remains disabled.

## 7. Plan 7 boundary

Plan 7 (separate approval) owns controlled mainnet canary, real-money qualification,
go/no-go, staged public launch, post-launch rollback. The 6D-prepared canary runbook
specifies (values **proposed**): max funded amount; max notional; permitted market; max
leverage; max order count; max duration; named approvers + **two-person approval**;
preflight; live monitoring; abort thresholds; auto-halt conditions; manual-halt; credential
revocation; withdrawal; evidence capture; rollback; post-run review; public-launch
decision. **No canary executes until separately approved.**

## 8. Environment and trust-boundary model

Five isolated environments (each with separate PostgreSQL DB, service accounts, KMS keys,
signer policies, secrets, provider credentials, API origin, emergency-gateway origin,
contract-registry records, chain/venue bindings, monitoring labels, audit-log
destinations): **local-dev** (docker-compose TimescaleDB pg16, fake KMS dev-only),
**automated-tests** (CI: PostgreSQL release gates + sqlite unit lanes), **testnet-staging**
(production-like; real testnet venue/chain; deployed signer/emergency stack),
**production/mainnet-disabled** (mainnet hard-disabled by default), **future
production/mainnet-enabled** (Plan 7 only). Rules: testnet evidence never satisfies a
mainnet gate; production defaults to mainnet-disabled; **no frontend flag, env var, DB
edit, or admin route may independently enable mainnet.**

## 9. Infrastructure and IAM architecture (Correction 3 + 4)

**IaC does not exist today.** Terraform is approved (Decision 6). 6A.1 authors modules
covering GCP project(s) per env; VPC + private networking; per-service least-privilege
service accounts; IAM bindings; Cloud KMS keys (dedicated testnet vs future-mainnet);
Secret Manager; **compute hosting — NOT pre-selected**; managed PostgreSQL; DNS; TLS;
Cloudflare Pages (`purp-app`, `purp-win`); the **independent** emergency-gateway origin;
monitoring; log sinks; alerting; backups.

**Compute-platform comparison (Correction 3, required in 6A.1; no premature Cloud Run
choice).** Compare **Cloud Run · GKE Autopilot/standard · Compute Engine · Confidential
VM · hybrid** (gateway/controller on a different platform than the signer). Evaluate:
child-process support; background-loop lifecycle; request-timeout behavior; scale-to-zero
risk; CPU allocation outside HTTP requests; private ingress; mTLS; fixed egress; workload
identity; Confidential Computing availability; raw-key memory isolation; health/restart;
region availability; operational complexity; cost. The signer, controller, and gateway
**may use different hosting models**. Platform is **not selected** until the matrix is
reviewed. **No `terraform apply` until the plan + inventory are approved.** Any exceptional
manual action is recorded in the env registry with an audit reference.

## 10. Database architecture (Correction 9)

PostgreSQL **16 approved** (Decision 8); **host + region unapproved** (Decision 9). 6A.1
**DB-host comparison** of at least **GCP Cloud SQL · existing Railway PostgreSQL · one
credible alternative**, evaluating: region compatibility with the selected compute; private
networking; TLS; IAM vs password auth; connection limits; pooling; HA; PITR; backups;
replicas; maintenance behavior; observability; export/migration portability; RPO; RTO;
cost. **Do not select a vendor merely because a config file references it.** Migration:
from `live11walletbind01`; new migrations `[proposed]` verified `upgrade → downgrade
(where safe) → re-upgrade` on **managed PostgreSQL** (sqlite is dev-only, never production
verification). Role matrix `[proposed]`: migration (DDL), application (DML, no DDL),
signer/controller (least-priv scoped), read-only operational. Backup/PITR/RPO/RTO drill
required before 6A completion (in 6A.2).

## 11. Signer-key terminology and custody analysis (Correction 2)

**Three distinct keys — do not conflate:**
1. **Venue signing key (VSK)** — the private key the Lighter SDK uses to sign orders.
2. **Data-encryption key (DEK)** — envelope key that encrypts the VSK at rest.
3. **Cloud KMS key-encryption key (KEK)** — the KMS key that wraps/unwraps the DEK.

**Current architecture (as reported):** the **VSK ultimately exists in raw form in the
short-lived signer child's memory** because the SDK requires it (`lighter-api-contract.md
§5`: `SignerClient(..., api_private_keys={idx: key}, ...)`); the VSK is **encrypted at
rest**; **Cloud KMS protects/unwraps the envelope material (the DEK/KEK), it is NOT
currently performing the venue signature.** Therefore: the current VSK is **not**
KMS-native or non-exportable; an HSM-backed KMS key **alone does not solve VSK custody**;
protection of the envelope KEK is **distinct** from protection and runtime exposure of the
VSK.

**Custody options 6A/6B must compare (with threat model):**
(a) **KMS-native signing** — only if the SDK can accept an external signing provider /
KMS-produced signature; (b) **current envelope encryption in a hardened isolated process**;
(c) **envelope encryption inside a Confidential VM**; (d) **another reviewed mechanism the
SDK can accept**. For each, evaluate: whether the raw VSK exists in process memory; memory
lifetime; crash-dump exposure; debugging exposure; process inspection; container/VM admin
access; snapshot exposure; rotation; revocation; auditability; disaster recovery;
operational complexity; cost.

**If the official SDK cannot accept an external signing provider or KMS-produced signature,
record that KMS-native signing is INCOMPATIBLE** — do not describe the envelope KEK as the
signing key. **Do not provision the final signing-key architecture before the compatibility
+ threat-model review.** Testnet key and future-mainnet key are separate;
future-mainnet should be HSM-backed **unless the compatibility report proves otherwise**.

**Region unselected** — evidence (venue/API latency, DB placement, KMS/HSM locations,
availability, DR, residency, cost) collected in 6A.1; recommendation for approval.

## 12. Emergency architecture

Deployed-controller proofs (6B): halt new exposure; cancel open orders; reconcile UNKNOWN;
flatten within limits; report exposure; fail-closed on stale pricing; manual recovery for
security/integrity incidents; revoke/disable signing policy. Independent-gateway tests with
frontend/API/signer down and venue partially down. **Shared-failure-domain disclosure**
(database, network, identity provider, DNS provider, hosting project, service account,
secrets) — eliminate avoidable shared domains or record them. Every connection states
fail-open vs **fail-closed**; the signer has **no generic public endpoint**; the API gains
**no arbitrary signing capability**.

## 13. Funding verification plan — testnet hard stop (Correction 7)

**Before generating or submitting any transaction, an official-source verification report
must prove:** authoritative testnet chain ID; authoritative RPC; USDG token address; token
decimals; spender; deposit contract; supported Lighter testnet account/subaccount
behavior; deployed bytecode or code hash; official documentation/provider confirmation;
verifier identity + timestamp.

**If official sources do not establish a valid testnet funding path: STOP the
funding-verification task; keep `CONTRACT_REGISTRY_UNVERIFIED`; do NOT substitute a locally
deployed mock; do NOT let a fixture or fork satisfy the external gate; return an
architecture + provider-escalation report.** A local/forked contract may test software
behavior but **cannot clear the external gate.** Testnet funding evidence must still cover
the full list (calldata comparison, allowance, approval, deposit, inclusion, confirmation
depth, reorg, duplicate, replacement, wrong token/spender/destination, wallet/agent/
subaccount mismatch, Lighter credit, settlement, withdrawal readiness). Chain confirmation
alone never satisfies funding readiness.

## 14. Provider work sequence (Correction 8)

**Candidate matrices belong in 6A.1.** Required sequence: (1) candidate research →
(2) legal/privacy/security review → (3) recommendation → (4) explicit selection approval →
(5) contract/account onboarding → (6) adapter implementation → (7) webhook-security review
→ (8) sandbox verification → (9) real testnet-staging verification. **Do not write adapters
around an unapproved speculative provider.** Categories: eligibility; wallet sanctions/risk
screening; email; push. ≥3 viable candidates where the market permits; evaluate
jurisdictions, data sources, false-positive process, webhook support + signing, API auth,
rate limits, latency, SLA, sandbox, retention, privacy, residency, subprocessors, incident
history, pricing, support, termination + deletion, lock-in, fallback. Eligibility +
screening **fail-closed**; email/push degrade-visible. **Credentials separate per
environment.** No provider named here; selection needs separate approval.

## 15. CSP ownership between 6A and 6D (Correction 5 — do not implement twice)

**Plan 6A** (implement, in testnet staging): inventory all required sources; create
environment-specific policies; configure the reporting endpoint; deploy **report-only**
CSP in testnet staging; collect + classify violations; remove unjustified sources;
**enforce** CSP in testnet staging; pass both frontend builds, unit, Playwright, and
accessibility under enforced CSP. **Plan 6D** (review/sign-off, not re-implementation):
independently review the final policies; confirm production/mainnet-disabled origins +
provider hosts; verify the production deployment headers; verify CSP reporting + alerts;
sign off that the **same reviewed policy** is ready for Plan 7. Directives to set:
`default-src, script-src, style-src, connect-src` (env-aware API origin), `img-src,
font-src, frame-src, frame-ancestors, worker-src, object-src, base-uri, form-action,
manifest-src, upgrade-insecure-requests`, reporting. No broad wildcards; no `unsafe-eval`;
any `unsafe-inline` documented + mitigated. (Shipped `_headers` already enforce
`frame-ancestors 'none'`, `object-src 'none'`, `base-uri`, `form-action`, nosniff,
referrer, Permissions-Policy, COOP.)

## 16. Dependency-remediation branch strategy (Correction 6)

Branch **`live-trading/plan-6a-dependency-remediation` from the approved Plan 5 head**;
full independent verification (both production builds, unit, Playwright, accessibility,
bundle scans, static-export); security review; **explicit merge approval into Plan 6A — do
not merge automatically.** The final Plan 6A report must state the remediation as: **merged
and verified · rejected and reverted · or deferred under a signed risk acceptance.** **No
unresolved High dependency advisory may silently proceed into Plan 7.** Advisory evidence:
three PostCSS Highs (`GHSA-qx2v-qp2m-jg93` CVSS 6.1, `GHSA-6g55-p6wh-862q` 7.5,
`GHSA-r28c-9q8g-f849` 7.5), `postcss <= 8.5.17`, build-time only (absent from `out/_next`),
patched via `next@16.2.12` (semver-major).

## 17. Observability and SLO plan

Metrics/logs/traces/dashboards/alerts for: API + signer availability/latency;
signing-rejection reasons; KMS errors; fencing conflicts; UNKNOWN orders; reconciliation
lag; active exposure; halt latency; incomplete emergency exits; stale pricing; funding
intents; chain confirmation; Lighter settlement; provider failures; eligibility expiry;
notification delivery; PostgreSQL health; migration status; backup success;
emergency-gateway availability. Each with SLO, warning + critical thresholds, alert
recipient, escalation, runbook, redaction. **Redaction:** no private keys (VSK/DEK/KEK
material), session tokens, complete signed payloads, screening details, or sensitive wallet
evidence in logs/traces.

## 18. Legal/compliance approval matrix

Role placeholders `BLOCKED_REQUIRED` until named owner + artifact: Product owner; Qualified
legal counsel; Compliance owner; Security owner; Operations owner; Launch authority. Review
areas: autonomous-trading disclosure; financial-risk disclosure; creation fee; **future**
performance fees; eligibility + prohibited jurisdictions; sanctions/screening; custody +
key control; privacy; data retention; provider DPAs; incident notification; support +
disputes; emergency authority; ToS. **This report claims no legal adequacy.**

## 19. Rollback and emergency-disable matrix

Distinct controls (a single global flag is insufficient): disable new registrations / new
agent creation / provisioning / new funding / activation / new exposure; **retain**
cancellation, emergency exit, reconciliation, withdrawal readiness; revoke signer policy;
disable KMS KEK; disable a provider adapter; platform read-only mode. Each `[proposed]`
with authoritative owner, storage location, propagation time, audit record, test procedure,
failure behavior, reversal procedure. Rehearsal: disable activation, halt all agents,
revoke signer credentials, confirm the **independent gateway still functions** — before any
launch package is signed.

## 20. Baseline backend failures (Correction 10)

The two accepted public performance-series failures
(`test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`,
`::test_performance_series_never_interpolates`) may remain documented during 6A.1 but
**must not remain indefinitely accepted.** Plan 6A must either **fix them with regression
tests** or produce a **root-cause report + explicit waiver** identifying: exact tests; root
cause; production impact; why unrelated to live trading; expiry date; owner; reconsideration
conditions. **By end of Plan 6D the full required release suite must have zero unexplained
failures.**

## 21. Stage branch and migration rules (Correction 11 + audit item 1)

**Exactly one branch point (no alternation).** `live-trading/plan-6a` branches from **the
final Plan 6 documentation head that is approved after this review** — i.e. the corrected
charter + implementation-plan commit at the moment of approval (its exact hash is pinned in
the Plan 6A plan at approval time). It is **not** the Plan 5 feature head (`458912b`), the
Plan 5 approval commit (`bf58b40`), an intermediate Plan 6 documentation commit, or a
bare "current HEAD". **Exception (deliberate, Correction 6):** the isolated
`live-trading/plan-6a-dependency-remediation` branch starts from the approved **Plan 5
head** so the dependency work is isolated from Plan 6 documentation churn; it merges into
`plan-6a` only on explicit approval.

Branch chain: `plan-6b` from approved 6A head; `plan-6c` from approved 6B head; `plan-6d`
from approved 6C head. Each stage: start with a **clean working tree**; record its branch
point; use
**unsquashed reviewable commits**; maintain a **single Alembic head**; **never edit an
applied migration**; provide **PostgreSQL migration evidence**; receive an
**approval-of-record documentation commit before the next stage begins**. **No stage may
claim completion based on another worktree's unreviewed output.**

## 22. Risks and unresolved questions

1. **Signer/VSK custody (High)** — SDK needs raw VSK in memory; KMS-native signing may be
   incompatible; envelope-in-Confidential-VM likely; prove on testnet or STOP (§11).
2. **Signing-domain discrepancy (High)** — elliot.ai vs Robinhood Chain unconfirmed (§11/§13).
3. **USDG testnet funding path (High)** — must be established from official sources or STOP
   (§13); no mock/fork substitution.
4. **No IaC today (Medium)** — codify in Terraform; no apply before approval (§9).
5. **Compute platform + region unselected (Medium)** — evidence-based comparison (§9/§11).
6. **DB host unselected (Medium)** — comparison required (§10).
7. **Provider fail-closed vs availability (Medium)** — §14.
8. **PostCSS/Next 16 (Medium)** — isolated branch; merged/rejected/waived (§16).
9. **Two baseline failures (Low)** — fix or root-cause+waiver by 6D (§20).

## 23. Explicit end state per stage

- **6A.1:** reviewed Terraform **plan** + cost/security evidence + all design matrices; **no
  cloud resource exists.**
- **6A.2:** production-like **testnet-staging** env verified (managed PostgreSQL, IAM,
  secrets, observability, enforced staging CSP, deploy/rollback, backup/PITR drill); **no
  signer trading, no external deposit.**
- **6B:** testnet signer + emergency stack deployed and drilled.
- **6C:** external **testnet** gates backed by real evidence (subject to §13 hard stop); **no
  mainnet tx.**
- **6D:** signed mainnet launch-readiness package for Plan 7; **mainnet remains disabled.**

No stage end state is satisfied by configuration or fixture-based tests alone.

---

## Explicit stop

Plan 6 implementation has **not** begun. No Plan 6 branch has been created. Plan 6A.1 will
not begin until its implementation plan is approved; Plan 6A.2 will not begin until the
6A.1 Terraform plan + resource inventory are separately approved. No mainnet transaction
will occur in Plan 6; all Plan 3/4/5 external gates remain `BLOCKED_REQUIRED`.
