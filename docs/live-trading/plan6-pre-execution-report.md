# Plan 6 — Pre-Execution Report (planning only)

**Status: NOT STARTED.** Planning document only. No Plan 6 code, schema, migration,
configuration, provider adapter, infrastructure, or deployment has been created. This
revision follows the approved charter: Plan 6 ends at a **testnet-qualified,
production-like deployment with a signed mainnet launch-readiness package**; mainnet
canary and public launch are Plan 7.

Baseline: Plan 5 approved-of-record `bf58b40`; feature head `458912b`; branch
`live-trading/plan-5`; Alembic head `live11walletbind01`.

### Work-type legend (nothing is "complete" from config/fixture tests alone)

`[CODE]` repo code/schema/migration/test · `[INFRA]` infra deployment · `[EXT-VERIFY]`
external verification against a live third party/chain · `[PROVIDER]` provider
selection + onboarding · `[LEGAL]` legal/compliance approval · `[OPS]` operational
drill/rehearsal · `[LAUNCH]` public-launch action.

> **Completion rule.** An item is complete only when its real-world artifact exists
> and has been exercised against the real dependency. Configuration-based or
> fixture-based tests are necessary but never sufficient.

---

## 1. Current-state evidence and exact repository map

Verified by inspection of the working tree at `bf58b40` (paths that exist today).

### 1.1 Deployables

| Deployable | Source path (exists) | Build | Test | Runtime | Current hosting target | Ingress | DB access | Secret access | Health | Readiness | Deployment status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Consumer API | `apps/api` | Render: `pip install -r requirements.txt`; Railway: `apps/api/Dockerfile` | `pytest` (2621 collected) | `uvicorn app.main:app` | Railway (`apps/api/railway.toml`, Dockerfile) — prod host `purp-api-production.up.railway.app`; Render blueprint (`render.yaml`, free/**sqlite ephemeral**, demo only) | public | PostgreSQL via injected `DATABASE_URL` (Railway); sqlite on Render | env-injected | `GET /health`, `GET /health/venues` (`app/main.py:924,929`) | live-agent readiness is a domain response (`/v1/live/agents/{id}/readiness`), not a process probe | **deployed (Railway) for prior plans**; Plan 6 target = production-like testnet |
| API worker | `apps/api` (`Dockerfile.worker`, `railway.worker.toml`) | `apps/api/Dockerfile.worker` | shares `apps/api` suite | `python start_worker.py` | Railway worker | private | PostgreSQL | env-injected | n/a | n/a | deployed for prior plans |
| Agent app (Launchpad) | `apps/app` | `npm run build` (`output:export`) | `vitest` (52), `playwright` (17) | static assets (no server) | Cloudflare Pages project `purp-app` (`apps/app/wrangler.toml`) → app.purp.win | public (static) | none (calls API from browser) | none client-side | n/a (static) | n/a | deployed |
| Marketing/market site | `apps/web` | `npm run build` (also has `apps/web/Dockerfile`) | `vitest` (20) | static assets | Cloudflare Pages project `purp-win` (`apps/web/wrangler.toml`) → purp.win / purp-win.pages.dev | public (static) | none client-side | none client-side | n/a | n/a | deployed |
| Isolated signer | `services/signer` (`app/{entrypoint,main,child,kms,envelope,venue_signer}.py`, `Dockerfile`, `db_roles.sql`, `requirements.txt`, `tests/`) | `services/signer/Dockerfile` (uid 10001) | `pytest` (service `tests/`) | `python -m app.entrypoint` (mTLS-private server + short-lived child) | **GCP (documented in `docs/live-trading/plan3-gcp-deployment.md`), NOT codified as IaC and NOT executed** | **private only (mTLS)** | dedicated `StateProvider` (DB) wired at deploy | GCP KMS via `PURP_SIGNER_KMS_KEY`; fail-closed `UnavailableKmsPort` default | via emergency-controller quorum | fail-closed if no KMS/DB | **built, not deployed** |
| Emergency controller | `services/emergency-controller` (`app/{entrypoint,health_quorum,runner}.py`, `Dockerfile`, `requirements.txt`, `tests/`) | `Dockerfile` (uid 10002) | `pytest` | `python -m app.entrypoint` (control loop, mTLS to signer/Lighter, **holds no credential, signs nothing**) | GCP (documented, not codified/executed) | private only | least-priv DB role | none (holds no key) | `health_quorum.py` | quorum-based | built, not deployed |
| Emergency gateway | `services/emergency-gateway` (`app/{entrypoint,gateway,cli}.py`, `Dockerfile`, `requirements.txt`, `tests/`) | `Dockerfile` (uid 10003) | `pytest` | `python -m app.entrypoint` (behind IAP/authenticated LB, mTLS to controller, **closed 4-op surface, holds no credential**) | GCP **independent origin** (documented, not codified/executed); frontend links via `NEXT_PUBLIC_EMERGENCY_GATEWAY_URL` | authenticated public (independent origin) | none directly (via controller) | `PURP_EMERGENCY_GATEWAY_TOKEN` | — | — | built, not deployed |

### 1.2 Shared packages (not independently deployable)

- `packages/purp_trading_core` — shared trading domain core, imported by `apps/api`
  and all three `services/*` (copied into each service image).
- `packages/purp-client` — generated TS client; `npm run generate`
  (`openapi-typescript ../../openapi/openapi.json`), `check:drift`, `typecheck`.
  Consumed by both frontends; not deployed.
- `packages/shared` — `constants.ts` (shared frontend constants).

### 1.3 Contract generation, migrations, deployment & CI files (exist today)

- **OpenAPI generation:** `scripts/export_openapi.py` (`--check` mode); committed
  `openapi/openapi.json` + `openapi.yaml`; regenerates `packages/purp-client/src/generated/schema.ts`.
- **Alembic:** `apps/api/alembic/` (env from `settings.database_url`), head
  `live11walletbind01`; `apps/api/alembic.ini`.
- **Deployment files (exist):** `apps/api/{Dockerfile, Dockerfile.worker, railway.toml,
  railway.worker.toml}`; `apps/web/{Dockerfile, wrangler.toml}`; `apps/app/wrangler.toml`;
  `render.yaml` (Render blueprint, sqlite/demo); `docker-compose.yml`
  (TimescaleDB pg16 + api + web, local); `services/*/Dockerfile`;
  `apps/{app,web}/public/_headers` and `apps/web/public/_redirects`.
- **CI:** `.github/workflows/contracts.yml` — "Backend contracts": on PostgreSQL runs
  `alembic upgrade head && alembic check`, `export_openapi.py --check`,
  `verify_live_sdk.py`, `pytest app/tests/postgres_release_gate.py`,
  `pytest app/tests/redis_release_gate.py`, `pytest -q`; plus a **Railway deploy job
  that is AUTHORED, NOT EXECUTED** (Phase 6 WS5). This is the only CI workflow.
- **Infrastructure-as-code:** **NONE exists** — no Terraform/Pulumi/cloudbuild.yaml/
  k8s manifests. GCP topology is prose in `docs/live-trading/plan3-gcp-deployment.md`
  (explicitly "not executed from this environment"). Signer/KMS analysis exists in
  `docs/live-trading/plan3-signer-kms-report.md`. Lighter contract facts in
  `docs/live-trading/lighter-api-contract.md` and `lighter-robinhood-verification.md`.
- **Secrets/env documentation:** environment variables referenced by code include
  `DATABASE_URL`, `PURP_CORS_ORIGINS`, `PURP_SIGNER_KMS_KEY`, `PURP_SIGNER_LIGHTER_URL`,
  `PURP_SIGNER_CHAIN_ID`, `PURP_EMERGENCY_GATEWAY_TOKEN`, `NEXT_PUBLIC_API_BASE_URL`,
  `NEXT_PUBLIC_ENVIRONMENT`, `NEXT_PUBLIC_EMERGENCY_GATEWAY_URL`. There is no single
  consolidated secrets/env registry doc yet — **Plan 6A must author one.**

> Anticipated future paths (e.g. new provider adapters, IaC modules, new migrations)
> are called out as `[proposed]` below and are NOT represented as existing.

## 2. Scope exclusions (recorded decisions)

Plan 6 will **not** include, and none may occur during Plan 6:
- any mainnet transaction; any mainnet-funded agent;
- public launch; unrestricted production activation;
- **performance-fee collection** (see §10) — obligations remain `ACCRUED_UNPAID`;
  no transfer/debit/allowance/settlement/collection adapter, no signer transfer
  capability, no frontend implying fees were collected;
- Plan 7 items: controlled mainnet canary, real-money launch qualification, go/no-go
  authorization, staged public launch, post-launch rollback.

The existing 20 USDG **creation-fee** workflow stays in scope only to qualify its
externally-verified **testnet** behavior.

---

## 3. Plan 6A — Production foundation (detailed plan)

**Branch `[proposed]`:** `live-trading/plan-6a`. Own migration/deployment boundary.

| # | Task | Type | Exact files / systems | Prerequisite | Action | Test / external verification | Required evidence | Failure condition | Rollback | Owner | Blocks next stage? |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A1 | Authoritative env/secrets registry | [CODE] | new `docs/live-trading/plan6-environments.md` `[proposed]` | §4 map | enumerate every env/secret per environment | peer review; cross-check against code refs | complete registry, no secret values | missing/oversecret var | revert doc | Product owner | yes |
| A2 | IaC decision + skeleton (no apply) | [CODE] | `[proposed]` `infra/` (Terraform recommended, §9) | A1 | author IaC structure; do not `apply` | `terraform validate`/`plan` only | plan output, no apply | drift from console | delete module | Ops owner | yes |
| A3 | Environment isolation model | [CODE][INFRA] | `render.yaml`, `railway*.toml`, `wrangler.toml`, `[proposed]` env configs | A1 | define 5 environments (§8) | config review; separate projects provisioned | project/DB/SA IDs per env | shared resource across envs | teardown env | Ops owner | yes |
| A4 | Managed PostgreSQL (testnet staging) | [INFRA] | provider console + A2 IaC | A3 | provision managed PG (version §10) | connect + `alembic upgrade head`; `alembic check` | instance id, version, `alembic current==head` | migration fails on PG | drop instance | Ops owner | yes |
| A5 | PostgreSQL integration lane | [CODE] | `apps/api/app/tests/postgres_release_gate.py` (exists) + `[proposed]` new cases | A4 | extend gate: constraints, partial indexes, concurrent idempotency, row locking, CAS/fencing, isolation, pooling | `pytest …/postgres_release_gate.py` on **PostgreSQL** | passing run against managed PG | any concurrency gate fails | fix or revert | API owner | yes |
| A6 | Backup/restore + PITR drill | [OPS] | managed PG | A4 | take backup; restore to scratch; verify | restore drill record; RPO/RTO measured | drill log + timings | restore fails | n/a (drill) | Ops owner | yes |
| A7 | Secrets + IAM | [INFRA] | Secret Manager, service accounts | A2,A3 | create least-priv SAs + secrets per env | access test per role | role matrix, deny-by-default proof | over-broad IAM | revoke binding | Security owner | yes |
| A8 | Production observability | [CODE][INFRA] | metrics/log/trace exporters `[proposed]` | A3 | wire metrics/logs/traces + dashboards (§17) | synthetic events visible; redaction check | dashboards, alert routes | secrets in logs | disable sink | Ops owner | yes |
| A9 | CSP completion (report-only→enforce) | [CODE] | `apps/app/public/_headers`, `apps/web/public/_headers` | A8 | §15 process | both builds + lifecycle E2E + violation capture | enforced CSP, 0 unjustified violations | app/API breakage | revert `_headers` | Security owner | yes (for 6D) |
| A10 | Dependency remediation (isolated) | [CODE] | `apps/{app,web}/package.json` | — | §16 (own branch) | both builds, vitest, playwright, axe, bundle scans | green run or risk-acceptance | build/E2E regression | revert upgrade | Security owner | no (parallel) |
| A11 | Deploy + rollback pipelines | [CODE][INFRA] | `.github/workflows/*` `[proposed]`, activate the authored Railway job under control | A2,A3,A7 | codify deploy + rollback; keep guarded | dry-run deploy to testnet staging | pipeline run logs | deploy to wrong env | pipeline rollback | Ops owner | yes |

**6A end state:** a production-like **testnet** environment exists on managed
PostgreSQL with isolation, secrets/IAM, observability, completed CSP, and
deploy/rollback pipelines. **No signer-backed trading or external deposit performed.**

## 4. Plan 6B — Signer and emergency infrastructure (detailed plan)

**Branch `[proposed]`:** `live-trading/plan-6b`.

| # | Task | Type | Exact files / systems | Action | Verification | Evidence | Failure | Rollback | Owner | Blocks next? |
|---|---|---|---|---|---|---|---|---|---|---|
| B1 | Signing-algorithm compatibility proof | [CODE][EXT-VERIFY] | `services/signer/app/{kms,child,venue_signer}.py`, `packages/purp_trading_core`, Lighter SDK 1.1.1 | resolve §11 questions; compare SDK vs KMS result | known-answer + testnet venue acceptance | signed compat report (§11) | KMS cannot produce required sig safely → **STOP + decision report** | n/a | Security owner | yes |
| B2 | GCP KMS/HSM architecture | [INFRA][CODE] | Cloud KMS/HSM, `PURP_SIGNER_KMS_KEY` | per B1 outcome, provision testnet key (dedicated) | key exists, non-exportable, IAM-bound | key id, IAM, rotation/disable procedure | exportable key introduced | disable key | Security owner | yes |
| B3 | Isolated signer deployment | [INFRA] | `services/signer/Dockerfile`, `db_roles.sql` | deploy private (mTLS), no public endpoint | reachable only via mTLS; public probe denied | deploy record, network policy | any public signer endpoint | tear down | Ops owner | yes |
| B4 | Emergency-controller deployment | [INFRA] | `services/emergency-controller` | deploy control loop, least-priv DB role | independent of API/workers | deploy record | shares API privileges | tear down | Ops owner | yes |
| B5 | Emergency-gateway deployment | [INFRA] | `services/emergency-gateway` | deploy on **independent origin** behind IAP | reachable with app/API down | independent-origin proof | shared failure domain unrecorded | tear down | Ops owner | yes |
| B6 | Service-to-service auth | [INFRA][CODE] | mTLS, `PURP_EMERGENCY_GATEWAY_TOKEN` | wire mTLS + tokens between browser↔gateway↔controller↔signer | authz matrix (§12) enforced | connection matrix evidence | any unauthenticated hop | revoke certs | Security owner | yes |
| B7 | Fencing + revocation validation | [CODE][EXT-VERIFY] | signer CAS/fencing, credential lifecycle | run §11 scenario list on deployed signer | all 15 scenarios pass on deployed testnet signer | scenario evidence bundle | any transfer/withdraw possible | disable signer key | Security owner | yes |
| B8 | Deployed emergency drills | [OPS][EXT-VERIFY] | full stack | run §12 emergency drills | halt/cancel/reconcile/flatten/exposure/revoke proven live | drill records | fails-open anywhere | credential disable | Ops owner | yes |

**6B end state:** the **testnet** signer + emergency stack is deployed and drilled;
external protected-order and funding gates may still be blocked.

## 5. Plan 6C — External testnet verification (detailed plan)

**Branch `[proposed]`:** `live-trading/plan-6c`.

| # | Task | Type | Exact systems | Action | Verification | Evidence | Failure | Owner | Blocks next? |
|---|---|---|---|---|---|---|---|---|---|
| C1 | Signing-domain verification (testnet) | [EXT-VERIFY] | RH Lighter testnet | verify official signing domain (resolve elliot.ai vs RH-Chain, §11) | readiness gate flips only on real verification | signed-domain evidence | domain mismatch unresolved | Security owner | yes |
| C2 | Real protected testnet orders | [EXT-VERIFY] | deployed signer + Lighter testnet | submit protected orders | venue acceptance + fencing + reconciliation | order/recon evidence | reject/nonce/sig errors (21120/21104…) | API owner | yes |
| C3 | Verified USDG contract registry (testnet) | [CODE][EXT-VERIFY] | contract-registry (§13 fields) | register verified entry from **official sources** | bytecode/code-hash + source ref recorded | registry entry evidence | address from docs only | Security owner | yes |
| C4 | Real external testnet deposit | [EXT-VERIFY] | external wallet + chain + Lighter | perform deposit via backend-generated calls | §13 evidence list; SETTLED only after Lighter credit | full deposit evidence bundle | chain-confirm treated as funded | API owner | yes |
| C5 | Provider onboarding + live calls | [PROVIDER][EXT-VERIFY] | eligibility, screening, email, push | onboard selected providers (post §14 approval); real sandbox/prod calls | each provider returns real result; fail-closed proven | per-provider evidence | provider fails open | Compliance/Product | yes |
| C6 | Comms + eligibility verification | [EXT-VERIFY] | email/push/eligibility/screening | verify email + push delivery, eligibility expiry, screening match handling | real delivery + fail-closed eligibility/screening | evidence per §9 | delivery blocks emergency path | Ops owner | yes |

**6C end state:** all external **testnet** gates supported by real evidence. **No
mainnet transaction occurs.**

## 6. Plan 6D — Mainnet readiness qualification (detailed plan)

**Branch `[proposed]`:** `live-trading/plan-6d`.

| # | Task | Type | Action | Evidence | Owner | Blocks launch? |
|---|---|---|---|---|---|---|
| D1 | Independent deployed-system security assessment | [OPS] | third-party review + pentest of deployed testnet stack | assessment report + remediations | Security owner | yes (Plan 7) |
| D2 | Legal + compliance approvals | [LEGAL] | obtain §18 approvals with named owners + artifacts | signed approvals | Legal/Compliance owners | yes |
| D3 | Operational runbooks + rehearsals | [OPS] | author + rehearse §17/§19 runbooks | rehearsal records | Ops owner | yes |
| D4 | Production CSP enforcement | [CODE] | flip 6A CSP report-only→enforce; re-verify builds+E2E | enforced CSP + green E2E | Security owner | yes |
| D5 | Dependency disposition | [CODE][LEGAL] | 6A remediation done, or documented risk acceptance | acceptance or fix record | Security owner | yes |
| D6 | Monitoring + on-call readiness | [OPS] | verify §17 alerts live; staff on-call | on-call schedule + alert test | Ops owner | yes |
| D7 | Plan 7 mainnet-canary runbook (prepared, not executed) | [OPS] | author §7 runbook with proposed caps | runbook doc | Launch authority | yes |
| D8 | Go/no-go authority matrix | [OPS] | define named approvers + two-person rule | authority matrix | Launch authority | yes |

**6D end state:** a **signed launch-readiness package** exists for Plan 7. **Mainnet
remains disabled.**

## 7. Plan 7 boundary and mainnet-canary package (prepared in 6D, not executed)

Plan 7 (separate approval) covers controlled mainnet canary, real-money launch
qualification, go/no-go, staged public launch, and post-launch rollback. The 6D-prepared
canary runbook must specify (values **proposed**, not executed in Plan 6):
max funded amount; max notional exposure; permitted market; max leverage; max order
count; max run duration; named approvers + two-person approval; preflight checklist;
live monitoring; abort thresholds; automatic-halt conditions; manual-halt procedure;
credential-revocation procedure; fund-withdrawal procedure; evidence capture; rollback;
post-run review; public-launch decision. **No canary executes until separately approved.**

## 8. Environment and trust-boundary model

Five isolated environments, each with **separate** PostgreSQL DB, service accounts,
KMS keys, signer policies, secrets, provider credentials, API origin, emergency-gateway
origin, contract-registry records, chain/venue bindings, monitoring labels, and
audit-log destinations:

1. **local-dev** — docker-compose (TimescaleDB pg16), fake KMS (dev-only), no real venue.
2. **automated-tests** — CI (PostgreSQL release gates + sqlite unit lanes), no external calls.
3. **testnet-staging** — production-like; real testnet venue/chain; deployed signer/emergency stack (6A–6C).
4. **production/mainnet-disabled** — production infra with **mainnet hard-disabled by default**.
5. **future production/mainnet-enabled** — Plan 7 only.

**Trust boundaries.** Browser (public) → Consumer API (public) → PostgreSQL (private).
Signer (private, mTLS only) ← Emergency controller (private) ← Emergency gateway
(independent authenticated origin). Venue/Chain RPC/providers are external egress.
**Rules:** testnet evidence never satisfies a mainnet gate; production defaults to
mainnet-disabled; **no frontend flag, env var, DB edit, or admin route may independently
enable mainnet** (enablement requires a controlled, multi-owner Plan 7 action).

## 9. Infrastructure and IAM architecture

**IaC does not exist today** (§1.3). Recommendation `[proposed]`, not implemented:
Terraform under `infra/` with per-environment workspaces covering — GCP project(s)
per environment; VPC + private networking for signer/controller; service accounts
(one per service, least-privilege); IAM bindings; Cloud KMS keys (dedicated testnet vs
future-mainnet); Secret Manager entries; hosting (recommend **Cloud Run** for the
stateless private services behind internal LB + IAP; GKE only if a persistent control
loop demands it — decide in 6B); managed PostgreSQL; DNS; TLS; Cloudflare Pages
(`purp-app`, `purp-win`); the **independent** emergency-gateway origin; monitoring;
log sinks; alerting; backup policies. Manual console configuration must not be the
authoritative production definition; any exceptional manual action must be recorded in
the 6A env registry with an audit reference. **Approval required before any IaC apply.**

## 10. Database architecture

- **Engine:** PostgreSQL (CI already runs `alembic check` + `postgres_release_gate.py`
  on PostgreSQL; local uses TimescaleDB pg16). Production version recommendation
  `[proposed]`: PostgreSQL 16 managed. **sqlite checks are dev-only and never count as
  production verification.**
- **Migration:** from `live11walletbind01`; new Plan 6 migrations `[proposed]` extend
  the chain; verify `upgrade → downgrade (where safe) → re-upgrade` on **managed
  PostgreSQL**; verify constraints, partial indexes, concurrent idempotency, row
  locking, CAS/fencing, transaction isolation, connection pooling, failover.
- **Role matrix `[proposed]`:** migration role (DDL), application role (DML, no DDL),
  signer/controller roles (least-priv, scoped tables), read-only operational role.
- **Pooling:** decide app-side pool vs pgbouncer in 6A (evidence-based).
- **Backup:** retention, RPO, RTO `[proposed]` in 6A with a **real backup/restore + PITR
  drill required before 6A completion.**

## 11. Signer compatibility analysis (central open decision)

**Grounded facts (from `docs/live-trading/lighter-api-contract.md §5` + `services/signer`):**
- The Lighter SDK `SignerClient(url, api_private_keys={idx: key}, account_index)`
  **requires a raw private key in memory**; signing (`sign_create_order`) and
  submission (`send_tx`) are separate calls.
- Current custody is **KMS envelope encryption** (`services/signer/app/kms.py`
  `GcpKmsPort`): KMS is a KEK that wraps/unwraps a data key; the raw signing key is
  unwrapped **only inside the short-lived child** (`child.py`) and handed to the SDK.
  Default is fail-closed `UnavailableKmsPort` (no key ⇒ cannot sign).
- The pinned signer targets the **elliot.ai** signing domain; **Robinhood Chain
  Lighter compatibility is unconfirmed** and must be verified on testnet.

**Open questions Plan 6A/6B must resolve with evidence:** signing algorithm; curve;
digest format; canonical serialization; domain separation; recovery-ID requirements;
public-key/address derivation; SDK assumptions; **whether signing requires raw
private-key material** (current evidence says **yes**, via the SDK).

**Compatibility proof (required):** compare a known canonical signing payload across —
official SDK result; proposed KMS result; recovered signer identity; testnet venue
acceptance. **Consequence:** if the SDK requires raw key material (as current evidence
indicates), a **KMS-native non-exportable signing key is likely NOT usable directly**;
the reviewed fallback is the **envelope model inside a hardened boundary (KMS-wrapped
key unwrapped only in the isolated Confidential-VM child)** — **never** a plaintext or
exportable production key. If Cloud KMS cannot produce the exact required signature
safely, **STOP and return an architecture decision report** (do not proceed to 6C).
**Key separation:** dedicated testnet key; dedicated future-mainnet key
(**HSM-backed unless the compatibility report proves otherwise**); separate service
accounts; least-privilege IAM; rotation/disable procedure; audit logging; no key
material in app env vars; no browser-accessible signing.

**Region:** **unselected — no region chosen without evidence.** 6A must provide
measured venue/API latency, DB placement, supported KMS/HSM locations, availability,
DR, data-residency, and cost, then recommend a region for approval.

## 12. Emergency architecture

Deployed-controller proofs required (6B/B8): halt new exposure; cancel open orders;
reconcile UNKNOWN outcomes; flatten within approved limits; report remaining exposure;
remain fail-closed on stale pricing; require manual recovery for security/integrity
incidents; revoke/disable signing policy. **Independent-gateway tests** while: main
frontend down; normal API down; signer down; venue partially down. **Shared-failure-domain
disclosure** for the gateway across: database, network, identity provider, DNS provider,
hosting project, service account, secrets — eliminate avoidable shared domains or record
them explicitly. Every connection's failure mode must state **fail-open vs fail-closed**;
the signer has **no generic public endpoint** and the consumer API gains **no arbitrary
signing capability**.

**Connection matrix (protocol/auth/authz/encryption/timeout/retry/idempotency/rate-limit/
failure-mode/open-closed) `[proposed]` to be finalized in 6B:** browser↔API (HTTPS, session
token, per-agent authz, TLS, closed); API↔PostgreSQL (TLS, role auth, closed); API↔signer
(**none direct** — API never signs); controller↔signer (mTLS, closed); gateway↔controller
(mTLS + token, closed); controller/signer↔venue (HTTPS + venue key, closed); API↔chain RPC
(HTTPS, closed); API↔providers (HTTPS + provider auth + signed webhooks, eligibility/screening
**closed**, email/push **degrade-visible**).

## 13. Funding verification plan

**Contract-registry entry requires (no doc-only/manual-copy registration):**
environment; chain ID; token address; token decimals; spender; destination contract;
**deployed bytecode or code hash**; official source reference; verification timestamp;
verifier identity; expiry/review date; registry version.

**Testnet external funding evidence must cover:** generated transaction summary;
wallet + chain verification; **exact calldata comparison**; allowance; approval; deposit;
chain inclusion; confirmation depth; reorg handling; duplicate submission; transaction
replacement; wrong token; wrong spender; wrong destination; wallet mismatch; agent
mismatch; subaccount mismatch; Lighter credit; settlement; withdrawal readiness.
**Chain confirmation alone must NOT satisfy funding readiness** (SETTLED only after
Lighter credit + reconciliation). The **unresolved testnet chain/contract discrepancy**
(noted in `lighter-robinhood-verification.md`) must be investigated and resolved from
**official sources** before transaction generation is enabled.

## 14. Provider candidate matrices (evaluation required; selection needs approval)

For each category — **eligibility**, **wallet sanctions/risk screening**, **email**,
**push** — 6A/6C must produce a candidate matrix (≥3 viable candidates where the market
permits) evaluating: supported jurisdictions; data sources; false-positive process;
webhook support + signing; API auth; rate limits; latency; availability/SLA; sandbox;
data retention; privacy terms; data residency; subprocessors; incident history; pricing;
support; termination + data deletion; vendor lock-in; fallback behavior. The report may
**recommend** but must show evidence and trade-offs. **Selection requires separate
approval.** Eligibility + wallet-screening failures remain **fail-closed**; email/push
degradation must **not** block emergency execution but must surface as a readiness/delivery
incident per approved policy. (No candidates are named here — the matrices are a Plan 6
deliverable, not fabricated in advance.)

## 15. Security and CSP plan

Separate policies for `apps/app` and `apps/web`. Process: (1) inventory scripts, styles,
fonts, images, frames, workers, API origins; (2) deploy `Content-Security-Policy-Report-Only`;
(3) collect staging violations; (4) remove unjustified sources; (5) review any inline
script/style necessity; (6) deploy enforced CSP; (7) verify both static-export builds +
lifecycle E2E; (8) configure violation reporting + alerting. Explicit directives to set:
`default-src`, `script-src`, `style-src`, `connect-src` (environment-aware API origin),
`img-src`, `font-src`, `frame-src`, `frame-ancestors`, `worker-src`, `object-src`,
`base-uri`, `form-action`, `manifest-src`, `upgrade-insecure-requests`, reporting.
**No broad wildcards; no `unsafe-eval`.** Any `unsafe-inline` requires documented
necessity + mitigation. Current shipped `_headers` already enforce `frame-ancestors 'none'`,
`object-src 'none'`, `base-uri 'self'`, `form-action 'self'`, `nosniff`, referrer, a
Permissions-Policy, and COOP — the **remaining** work is `script-src`/`style-src`/
`connect-src`/`img-src`/`font-src`/`frame-src`/`worker-src`/`manifest-src`/reporting.
**Full production CSP is required before 6D completion.**

## 16. Dependency-remediation evidence

**Discrepancy reconciled.** Earlier text said "two High advisories"; the correct figure
is **three** PostCSS advisories (a `npm audit --json` at `apps/app` on `bf58b40`):

| Advisory | Severity | Vulnerable | Path (build toolchain) | Workspace | Reachability | Patched | Breaking |
|---|---|---|---|---|---|---|---|
| `GHSA-qx2v-qp2m-jg93` | High (CVSS 6.1) | `postcss <= 8.5.17` | next/tailwind/vite/autoprefixer → postcss | apps/app, apps/web | **build-time only** (absent from `out/_next`) | via `next@16.2.12` | semver-major |
| `GHSA-6g55-p6wh-862q` | High (CVSS 7.5) | `postcss <= 8.5.17` | same | apps/app, apps/web | build-time only | via `next@16.2.12` | semver-major |
| `GHSA-r28c-9q8g-f849` | High (CVSS 7.5) | `postcss <= 8.5.17` | same | apps/app, apps/web | build-time only | via `next@16.2.12` | semver-major |

Remediation is an **isolated** change (own branch, §3 A10): both production builds, unit,
Playwright, accessibility, bundle scans, static-export verification, rollback plan. It
**must not** be combined with signer/infra deployment. If it cannot land safely in 6A,
a **documented security risk acceptance is required before Plan 7** — the risk is not
silently carried into launch.

## 17. Observability and SLO plan

Metrics/logs/traces/dashboards/alerts for: API availability + latency; signer
availability + latency; signing-rejection reasons; KMS errors; fencing conflicts;
UNKNOWN orders; reconciliation lag; active exposure; halt latency; incomplete emergency
exits; stale pricing; funding intents; chain confirmation; Lighter settlement; provider
failures; eligibility expiry; notification delivery; PostgreSQL health; migration status;
backup success; emergency-gateway availability. Each with **SLO, warning threshold,
critical threshold, alert recipient, escalation, runbook, redaction**. **Redaction rule:**
no private keys, session tokens, complete signed payloads, screening details, or sensitive
wallet evidence in logs/traces (already: no analytics/logging in the live frontend code).

## 18. Legal/compliance approval matrix

Role placeholders (each `BLOCKED_REQUIRED` until a **named human owner + approval
artifact** exist): Product owner; Qualified legal counsel; Compliance owner; Security
owner; Operations owner; Launch authority. Required review areas: autonomous-trading
disclosure; financial-risk disclosure; creation fee; **future** performance fees;
eligibility + prohibited jurisdictions; sanctions/wallet screening; custody + key control;
privacy policy; data retention; provider DPAs; incident notification; user support +
disputes; emergency authority; terms of service. **This report claims no legal adequacy.**

## 19. Rollback and emergency-disable matrix

Distinct controls (a single global flag is insufficient). For each: authoritative owner;
storage location; propagation time; audit record; test procedure; failure behavior;
reversal procedure — all `[proposed]`, finalized in 6A/6B:

| Control | Retains |
|---|---|
| disable new registrations / new agent creation / provisioning / new funding / activation / new exposure | — |
| — | retain cancellation; emergency exit; reconciliation; withdrawal readiness |
| revoke signer policy; disable KMS key; disable a provider adapter; platform read-only mode | emergency exit + reconciliation always retained |

Rehearsal (6B/6D): disable activation, halt all active agents, revoke signer credentials,
confirm the **independent gateway still functions** — before any launch package is signed.

## 20. Exact tests, commands, and evidence required per stage

- **6A:** managed-PG `alembic upgrade head` + `alembic check`; `pytest
  app/tests/postgres_release_gate.py` on PostgreSQL; backup/restore + PITR drill record;
  both frontend production builds; CSP report-only violation capture; deploy/rollback
  pipeline dry-run logs; env/secret registry doc.
- **6B:** signer known-answer signature tests; the **15 deployed-signer scenarios**
  (known-answer, policy-approved, policy-rejected, stale fence, concurrent fence
  contention, duplicate request, request replay, signer restart, KMS unavailable, DB
  unavailable, venue timeout, UNKNOWN result, reconciliation, credential disable, signer-key
  disable) with evidence; proof that **withdrawal/arbitrary-transfer requests are
  structurally impossible**; emergency drills; independent-gateway-with-dependencies-down
  evidence. **Signer availability is never satisfied from a health endpoint alone.**
- **6C:** signed testnet signing-domain verification; protected-order + reconciliation
  evidence; verified contract-registry entry (all §13 fields incl. bytecode/code-hash);
  full external-deposit evidence bundle (§13); per-provider live-call evidence;
  eligibility-expiry + screening-match + email + push evidence.
- **6D:** independent security-assessment report; legal/compliance sign-offs; runbook
  rehearsal records; enforced CSP + green builds/E2E; dependency disposition; on-call +
  alert-test evidence; Plan 7 canary runbook.
- **Cross-cutting (every stage):** full backend suite green on **PostgreSQL** from the
  stage head (the two baseline public performance-series failures fixed or formally
  waived); OpenAPI `--check`; client drift + typecheck; both frontend builds + vitest +
  Playwright + axe; no-paper gate + self-test; bundle secret scans. **None of these
  alone marks an external gate complete.**

## 21. Risks and unresolved questions

1. **Signer/KMS compatibility (High).** Lighter SDK needs raw key material; KMS-native
   non-exportable signing may be impossible → envelope-in-Confidential-VM is the likely
   model; must be proven on testnet or STOP (§11).
2. **Signing-domain discrepancy (High).** elliot.ai vs Robinhood Chain Lighter unconfirmed;
   blocks protected orders until resolved (§11/§13).
3. **USDG contract/chain discrepancy (High).** Must be resolved from official sources
   before transaction generation (§13).
4. **No IaC today (Medium).** Production must be codified, not console-defined (§9).
5. **Region unselected (Medium).** Needs latency/residency/cost evidence (§11).
6. **Provider fail-closed vs availability (Medium).** Eligibility/screening closed;
   email/push degrade-visible (§14).
7. **PostCSS/Next 16 (Medium).** Isolated or risk-accepted before Plan 7 (§16).
8. **Two baseline backend failures (Low).** Public performance-series; fix or waive (§20).

## 22. Decisions requiring approval

Before implementation: (1) confirm 6A–6D charter + ordering; (2) signer custody model
after the §11 compatibility proof; (3) GCP region (evidence-based); (4) IaC tool +
`infra/` structure; (5) provider selections after §14 matrices; (6) production CSP
specifics + reporting destination; (7) Next 16 timing or risk acceptance; (8) managed
PostgreSQL version + role matrix; (9) legal/compliance named owners; (10) go/no-go
authority matrix + two-person rule; (11) Plan 7 canary caps.

### Recorded decisions (this report)

1. Plan 6 ends at testnet-qualified production readiness.
2. Mainnet canary and public launch move to Plan 7.
3. Performance-fee collection deferred; obligations remain `ACCRUED_UNPAID`; no
   transfer/allowance/settlement/collection adapter and no signer transfer capability
   added; no frontend implies collection. A separate future architecture report will
   cover fee collection **after** testnet live execution + reconciliation are proven.
4. GCP KMS compatibility must be proven before selecting the final signer-key architecture.
5. Future mainnet signing should use a non-exportable, HSM-backed key unless a reviewed
   compatibility report proves this impossible.
6. Hosting region remains unselected pending latency/availability/residency/cost evidence.
7. Provider selection remains unapproved pending candidate matrices.
8. Full production CSP is required before Plan 6D completion.
9. Dependency remediation must be isolated from critical signer/infrastructure work.
10. Legal/compliance approvals require named human owners and external artifacts.
11. No mainnet transaction may occur in Plan 6.
12. No public launch may occur in Plan 6.

## 23. Explicit end state per stage

- **6A:** production-like **testnet** env on managed PostgreSQL — isolation, secrets/IAM,
  observability, completed CSP, deploy/rollback pipelines — **no signer trading, no
  external deposit.**
- **6B:** testnet signer + emergency stack **deployed and drilled**; external order/funding
  gates may still be blocked.
- **6C:** all external **testnet** gates backed by **real evidence**; **no mainnet
  transaction.**
- **6D:** a **signed mainnet launch-readiness package** for Plan 7; **mainnet remains
  disabled.**

No stage end state is satisfied by configuration or fixture-based tests alone.

---

## Explicit stop

Plan 6 implementation has **not** begun. No Plan 6 implementation branch will be created
and Plan 6A will not begin until this revised report is approved. No mainnet transaction
will occur in Plan 6; all Plan 3/4/5 external gates remain `BLOCKED_REQUIRED` until
externally verified.
