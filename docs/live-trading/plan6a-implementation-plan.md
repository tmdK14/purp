# Plan 6A — Implementation Plan (planning only; execution NOT approved)

> **LEAN EXECUTION MODE (see `plan6-lean-execution-mode.md`) supersedes this document's organizational/process gates.** Named-owner requirements, approvals, sign-offs, two-person approval, approval-of-record, stage pauses, and provider-comparison prerequisites are NON-BLOCKING. Only technical dependencies (access/credentials/official protocol facts/failing build-test-deploy-signature-safety) may block development.


**Status: NOT STARTED.** This plan describes how Plan 6A would be executed. No branch,
code, configuration, migration, Terraform, cloud resource, secret, DNS entry, provider
account, or database has been created or changed by this document.

Plan 6A is split (charter Correction 4): **6A.1 = design + validated plan (no apply)**;
**6A.2 = controlled testnet-staging provisioning (separate approval, begins only after the
6A.1 Terraform plan + resource inventory are approved).** The Plan 6A approval-of-record
occurs after both complete.

Branch (charter §21, **not yet created**): `live-trading/plan-6a` from **the final Plan 6
documentation head approved after this review** (the corrected charter + this
implementation-plan commit; exact hash pinned at approval time — **not** the Plan 5 feature
head `458912b`, the Plan 5 approval `bf58b40`, an intermediate Plan 6 doc commit, or a bare
current HEAD). The isolated `live-trading/plan-6a-dependency-remediation` branch (Group 19)
deliberately starts from the approved **Plan 5 head** instead. Clean tree; single Alembic
head `live11walletbind01`; unsquashed reviewable commits; PostgreSQL migration evidence per
stage.

Per-task fields: **Read** (existing files) · **Write** (proposed create/modify) ·
**Interface** · **Command** · **Pre-impl failing check** · **Minimal step** · **Passing
result** · **Security review** · **Commit boundary** · **Rollback** · **Evidence**.

Legend: `[6A.1]` design/no-apply · `[6A.2]` gated provisioning. Work types as in the
charter.

---

## Group 1 — Deployment-state inventory + import/drift plan `[6A.1]` `[CODE][EXT-VERIFY read-only]` (audit item 4)

- **Read:** `render.yaml`, `apps/api/railway.toml`, `apps/api/railway.worker.toml`,
  `apps/app/wrangler.toml`, `apps/web/wrangler.toml`, `.github/workflows/contracts.yml`,
  `services/*/Dockerfile`.
- **Write:** `docs/live-trading/plan6a-deployment-inventory.md` (new) — inventory **plus** an
  import/recreate/drift plan (does **not** assume a clean-slate cloud account).
- **Interface:** for each deployable record provider deployment ID, revision, timestamp,
  environment, **commit hash**, public probe result, authenticated private status; then
  **ownership verification** (who owns the Railway API/worker + the two Cloudflare Pages
  projects), **drift detection** vs the repo config, an **import-vs-recreate decision per
  resource**, **protection against accidental replacement** (`lifecycle { prevent_destroy =
  true }` for stateful resources — managed DB, state bucket, KMS keys), and a documented
  **migration path from manually-configured resources** into Terraform.
- **Command:** read-only probes — `curl -sS -m45 -w '%{http_code}' https://purp-api-production.up.railway.app/health`;
  `curl` app.purp.win / purp.win; provider dashboards (manual, read-only). **No `terraform
  import` is executed in 6A.1** — imports (state-touching) are gated into 6A.2.
- **Pre-impl failing check:** the charter cannot state a running commit hash for any
  deployable; no import/drift/prevent_destroy plan exists.
- **Minimal step:** author the inventory + import/recreate/drift/prevent_destroy plan; mark
  each deployable with the honest status value (public 200 → "reachable" only, per item 13).
- **Passing result:** every deployable has current sourced status; running commit hashes
  captured or explicitly unknown; a per-resource import-vs-recreate decision with
  accidental-replacement protection recorded.
- **Security review:** no secret copied into the doc; no private endpoint probed
  unauthenticated; `prevent_destroy` on every stateful resource.
- **Commit boundary:** one docs commit.
- **Rollback:** revert doc.
- **Evidence:** the inventory + import/drift plan with probe outputs + provider IDs.

## Group 2 — Environment and secrets registry `[6A.1]` `[CODE]`

- **Read:** all `os.environ`/`process.env` refs — `apps/api/app/**`, `services/*/app/**`,
  `apps/app/lib/purp.ts`, `apps/app/lib/live/provider.tsx`, `apps/web/lib/api.ts`,
  `apps/app/features/live-agents/emergency-gateway-link.tsx`.
- **Write:** `docs/live-trading/plan6-environments.md` (new) — matrix of every env var/secret
  × 5 environments; **names only, no values.**
- **Interface:** columns `DATABASE_URL, PURP_CORS_ORIGINS, PURP_SIGNER_KMS_KEY,
  PURP_SIGNER_LIGHTER_URL, PURP_SIGNER_CHAIN_ID, PURP_EMERGENCY_GATEWAY_TOKEN,
  NEXT_PUBLIC_API_BASE_URL, NEXT_PUBLIC_ENVIRONMENT, NEXT_PUBLIC_EMERGENCY_GATEWAY_URL, …`.
  **Secrets boundary (audit item 6):** the registry records **names + consumers only, never
  values**, and distinguishes: (i) **Terraform-managed secret *metadata*** (Secret Manager
  entry name/version declared in TF); (ii) **secret *values* entered out-of-band** through an
  audited process (never in Git, TF variables committed to Git, TF state, plan artifacts, CI
  logs, shell history, or docs); (iii) **runtime secret access** (which SA reads which
  secret); (iv) **rotation**; (v) **revocation**; (vi) **environment separation**; (vii)
  **log + CI masking** (masked variables; shell-history avoidance). No VSK, plaintext DEK,
  provider credential, session secret, or emergency token may appear in any of those sinks.
- **Command:** `grep -rnoE '(os\.environ|getenv|process\.env)\.[A-Za-z_]+' apps services`.
- **Pre-impl failing check:** no consolidated registry exists today (charter §1.3).
- **Minimal step:** enumerate + classify each var by owner, sensitivity, per-env source, and
  the metadata-vs-value + rotation/revocation/masking columns above.
- **Passing result:** complete registry; every code env reference appears in it; the secrets
  boundary columns are populated.
- **Security review:** confirm zero secret values in the doc/Git; confirm out-of-band value
  entry + CI masking; confirm no secret can reach state/plan/logs/history.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the registry doc.

## Group 3 — Data-classification and log-redaction policy `[6A.1]` `[CODE]`

- **Read:** `apps/api/app/**` logging call sites; `services/*/app/**`; charter §17.
- **Write:** `docs/live-trading/plan6-data-classification.md` (new) +
  `[proposed]` `apps/api/app/tests/test_log_redaction.py`.
- **Interface:** classify VSK/DEK/KEK material, session tokens, signed payloads, screening
  details, wallet evidence as **never-log**; define a redaction filter contract.
- **Command:** `pytest apps/api/app/tests/test_log_redaction.py -q`.
- **Pre-impl failing check:** the new redaction test fails (asserts a would-be-logged secret
  is filtered; no filter exists yet).
- **Minimal step:** author policy + a redaction unit test that pins the never-log set.
- **Passing result:** redaction test passes; policy approved.
- **Security review:** verify the never-log set matches §17; verify no existing log statement
  emits a classified value.
- **Commit boundary:** one commit (doc + test). **Rollback:** revert. **Evidence:** policy +
  passing redaction test.

## Group 4 — Terraform state-backend design + bootstrap `[6A.1 design]` `[CODE]` (audit item 3)

- **Read:** (none exist) — confirm absence of `infra/`.
- **Write:** `infra/README.md`; `infra/backend.tf` (`[proposed]`, GCS remote state, per-env
  prefixes, state locking); `infra/versions.tf` (Terraform version constraint + **provider
  version pins** + committed `.terraform.lock.hcl` + pinned module sources);
  `docs/live-trading/plan6-tfstate-design.md` (new) explicitly addressing the **bootstrap
  problem**.
- **Interface:** `terraform { required_version="~>1.x"; backend "gcs" { bucket=…,
  prefix="env/<name>" } }`; the state doc defines: **backend technology** (GCS);
  **encryption** (CMEK via a dedicated KMS key, distinct from the venue KEK); **state
  locking** (GCS native / object generation); **versioning** (bucket object versioning);
  **retention** (lifecycle policy); **access-control model** (least-priv per-env SA; humans
  read-only-by-default); **break-glass access** (separately-audited elevated role, time-boxed);
  **audit logging** (Cloud Audit data-access logs on the bucket); **state backup/recovery**
  (versioned + periodic export); **testnet vs future-mainnet state separation** (separate
  buckets **and** projects, never shared prefixes); **no secrets in state** (secret *values*
  never written to state — see Group 6).
- **Bootstrap (the chicken-and-egg):** the state bucket itself is a **create action** and is
  therefore treated as a **6A.2 gated resource** — it is created by a **one-time, separately
  approved, minimal bootstrap** (its own tiny reviewed plan, or an audited manual creation
  recorded in the env registry with an audit reference), **never** by an unreviewed `apply`.
  Until then, 6A.1 validates with `-backend=false` (no remote state touched).
- **Command:** `terraform fmt -check`; `terraform init -backend=false && terraform validate`.
- **Pre-impl failing check:** `terraform validate` fails — `infra/` does not exist.
- **Minimal step:** author backend + versions + lock file + state-design doc; validate with
  `-backend=false`.
- **Passing result:** `fmt`/`validate` pass; lock file committed; **no bucket created.**
- **Security review:** CMEK; private/versioned/retained; audit logging; testnet/mainnet
  state isolation; no secret in state; bootstrap is gated + audited.
- **Commit boundary:** one commit. **Rollback:** delete `infra/`. **Evidence:** validate
  output + state-design doc + committed lock file.

## Group 5 — Terraform project/module structure `[6A.1]` `[CODE]`

- **Read:** `infra/versions.tf`, charter §9.
- **Write:** `infra/modules/{network,iam,kms,secrets,postgres,compute,dns,monitoring}/*.tf`
  (`[proposed]`, resources declared, **not applied**); `infra/envs/{local,test,testnet-staging,
  prod-mainnet-disabled}/main.tf`.
- **Interface:** module inputs/outputs (e.g. `module "postgres" { version="16"; … }`),
  per-env workspace wiring.
- **Command:** `terraform -chdir=infra/envs/testnet-staging validate`.
- **Pre-impl failing check:** validate fails (modules absent).
- **Minimal step:** author modules + one env composition; validate only.
- **Passing result:** all envs `validate` clean; **`terraform plan` deferred to Group 21.**
- **Security review:** least-privilege defaults; no public signer ingress declared; deny-by-default.
- **Commit boundary:** module-by-module commits. **Rollback:** delete modules. **Evidence:**
  validate outputs.

## Group 6 — Five-environment isolation `[6A.1]` `[CODE]`

- **Read:** `render.yaml`, `railway*.toml`, `wrangler.toml`, `infra/envs/*`.
- **Write:** `infra/envs/*` variable files; `docs/live-trading/plan6-environments.md` (extend).
- **Interface:** separate DB, SAs, KMS keys, signer policy, secrets, provider creds, API
  origin, gateway origin, registry records, chain/venue bindings, monitoring labels,
  audit-log destinations per env (charter §8).
- **Command:** `terraform validate` per env; a `[proposed]` lint asserting no shared resource
  IDs across envs.
- **Pre-impl failing check:** cross-env isolation lint fails (no per-env separation encoded).
- **Minimal step:** encode isolation; add the lint.
- **Passing result:** lint passes; testnet vars cannot reference mainnet resources.
- **Security review:** confirm mainnet-enabled env is inert/absent in 6A; production defaults
  mainnet-disabled.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** isolation lint output.

## Group 7 — Compute-platform comparison `[6A.1]` `[CODE]` (Correction 3)

- **Read:** `services/signer/app/{entrypoint,child}.py`, `services/emergency-controller/app/{entrypoint,runner}.py`,
  `services/emergency-gateway/app/entrypoint.py`, `plan3-gcp-deployment.md`.
- **Write:** `docs/live-trading/plan6-compute-comparison.md` (new).
- **Interface:** matrix Cloud Run / GKE Autopilot / GKE standard / Compute Engine /
  Confidential VM / hybrid × {child-process support, background loop, request timeout,
  scale-to-zero risk, non-HTTP CPU, private ingress, mTLS, fixed egress, workload identity,
  Confidential Computing, raw-key memory isolation, **crash-dump exposure**, **administrator/
  operator access to the running process**, health/restart, region availability, ops
  complexity, cost} (audit item 8 — crash-dump + admin-access columns are explicit).
- **Command:** N/A (research doc); cite official platform docs.
- **Pre-impl failing check:** charter currently names no reviewed platform choice.
- **Minimal step:** produce the matrix; recommend (do not select) per service, allowing
  different models for signer vs controller vs gateway.
- **Passing result:** reviewable matrix with evidence + trade-offs; platform unselected.
- **Security review:** raw-VSK memory isolation + Confidential Computing weighed for the signer.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the comparison doc.

## Group 8 — Signer-custody threat model `[6A.1]` `[CODE]` (Correction 2)

- **Read:** `services/signer/app/{kms,envelope,child,venue_signer,main}.py`,
  `docs/live-trading/lighter-api-contract.md` (§5), `plan3-signer-kms-report.md`.
- **Write:** `docs/live-trading/plan6-signer-custody-threat-model.md` (new).
- **Interface:** three-key model (VSK/DEK/KEK); options (a) KMS-native, (b) envelope in
  hardened process, (c) envelope in Confidential VM, (d) other SDK-acceptable; per-option
  evaluate raw-VSK-in-memory, memory lifetime, crash-dump, debugging, process inspection,
  container/VM admin, snapshot, rotation, revocation, auditability, DR, ops, cost.
- **Command:** `[proposed]` SDK-capability probe (in 6B against the real SDK) — documented,
  not run in 6A.1 (SDK not installable here).
- **Pre-impl failing check:** no threat model exists distinguishing the three keys.
- **Minimal step:** author the model; record the open compatibility question and the STOP
  condition (if SDK can't accept an external/KMS signature → KMS-native INCOMPATIBLE).
- **Passing result:** reviewable threat model; **final signing-key architecture NOT selected**
  (defer to 6B compatibility + review).
- **Security review:** confirm no design assumes the KEK is the signing key; confirm
  no-exportable-production-key rule.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the threat model.

## Group 9 — Region evidence collection `[6A.1]` `[EXT-VERIFY read-only]`

- **Read:** `plan3-gcp-deployment.md`, Group 7/10 docs.
- **Write:** `docs/live-trading/plan6-region-evidence.md` (new).
- **Interface:** measured venue/API latency, DB placement, KMS/HSM location support,
  availability, DR, data residency, cost per candidate region.
- **Command:** latency probes to the venue/API from candidate-region vantage points
  (read-only); cite provider region/KMS availability docs.
- **Pre-impl failing check:** region unselected; no latency evidence exists.
- **Minimal step:** collect evidence; recommend a region **for approval** (not selected).
- **Passing result:** evidence table + recommendation.
- **Security review:** residency/legal constraints noted.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** region evidence doc.

## Group 10 — PostgreSQL provider comparison `[6A.1]` `[CODE]` (Correction 9)

- **Read:** `docker-compose.yml` (TimescaleDB pg16), `apps/api/alembic/env.py`, `render.yaml`.
- **Write:** `docs/live-trading/plan6-postgres-host-comparison.md` (new).
- **Interface:** matrix **Cloud SQL / Railway PostgreSQL / one alternative** × {region
  compatibility, private networking, TLS, IAM vs password, connection limits, pooling, HA,
  PITR, backups, replicas, maintenance, observability, portability, RPO, RTO, cost}. PG16 fixed.
- **Command:** N/A (research); cite provider docs.
- **Pre-impl failing check:** host unapproved; no comparison exists.
- **Minimal step:** produce the matrix; recommend (not select) a host.
- **Passing result:** reviewable matrix; **vendor not chosen from a config-file reference.**
- **Security review:** private-networking + auth model per candidate.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the comparison doc.

## Group 11 — PostgreSQL role and pooling design `[6A.1]` `[CODE]`

- **Read:** `services/signer/db_roles.sql`, `apps/api/alembic/*`, `apps/api/app/**` DB session code.
- **Write:** `docs/live-trading/plan6-postgres-roles.md` (new) + `infra/modules/postgres/roles.tf`
  (`[proposed]`, not applied).
- **Interface:** roles — migration (DDL), application (DML, no DDL), signer/controller
  (least-priv scoped tables), read-only operational; pooling decision (app pool vs pgbouncer).
- **Command:** `terraform validate` on the postgres module.
- **Pre-impl failing check:** no role matrix beyond `services/signer/db_roles.sql` exists.
- **Minimal step:** author role matrix + pooling recommendation.
- **Passing result:** validated role module; documented pooling choice with evidence.
- **Security review:** deny-by-default; app role cannot DDL; signer role scope-limited.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** role doc + validate output.

## Group 12 — PostgreSQL integration-test lane `[6A.1]` `[CODE]`

- **Read:** `apps/api/app/tests/postgres_release_gate.py`, `redis_release_gate.py`,
  `.github/workflows/contracts.yml`.
- **Write:** extend `apps/api/app/tests/postgres_release_gate.py` with cases for constraints,
  partial indexes, concurrent idempotency, row locking, CAS/fencing, transaction isolation,
  connection pooling; `[proposed]` new fixtures.
- **Interface:** pytest markers; a local/CI PostgreSQL 16 service (docker-compose /
  GitHub service container) — **no cloud provisioning.**
- **Command:** `docker compose up -d db` (local pg16) then
  `apps/api $ DATABASE_URL=postgresql://… pytest app/tests/postgres_release_gate.py -q`.
- **Pre-impl failing check:** new concurrency cases fail/are absent before implementation.
- **Minimal step:** add the cases; run against **PostgreSQL** (not sqlite).
- **Passing result:** gate passes on PostgreSQL 16.
- **Security review:** confirm tests use an isolated ephemeral DB, no secrets.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** PostgreSQL gate run log.

## Group 13 — Backup/PITR/RPO/RTO plan `[6A.1 design]` `[CODE]`

- **Read:** Group 10/11 docs.
- **Write:** `docs/live-trading/plan6-backup-recovery.md` (new).
- **Interface:** backup schedule, retention, PITR window, RPO/RTO targets, restore procedure.
- **Command:** N/A in 6A.1 (the real drill is Group 25 in 6A.2).
- **Pre-impl failing check:** no backup/recovery plan exists.
- **Minimal step:** author the plan + drill procedure.
- **Passing result:** reviewable plan; drill scheduled for 6A.2.
- **Security review:** backup encryption + access control.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the plan doc.

## Group 14 — IAM and service-account matrix `[6A.1]` `[CODE]`

- **Read:** `infra/modules/iam/*`, Group 5/11 docs.
- **Write:** `infra/modules/iam/*.tf` (`[proposed]`) + `docs/live-trading/plan6-iam-matrix.md`.
- **Interface:** one SA per service; least-privilege bindings; workload identity; deny-by-default.
- **Command:** `terraform validate` + `[proposed]` `tfsec`/`checkov` on the IAM module.
- **Pre-impl failing check:** static IAM security scan flags absence/over-broad defaults.
- **Minimal step:** author SA matrix + bindings; scan.
- **Passing result:** validate + security scan clean; no `roles/owner`/wildcards.
- **Security review:** signer SA cannot access unrelated resources; no human-editable prod prod SA keys.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** IAM matrix + scan output.

## Group 15 — Network and ingress/egress design `[6A.1]` `[CODE]`

- **Read:** `services/*/app/entrypoint.py` (mTLS notes), charter §12.
- **Write:** `infra/modules/network/*.tf` (`[proposed]`) + `docs/live-trading/plan6-network-boundaries.md`
  with the connection matrix (protocol/auth/authz/encryption/timeout/retry/idempotency/
  rate-limit/failure-mode/open-closed).
- **Interface:** signer **no public ingress**; gateway independent authenticated origin;
  private mTLS between gateway↔controller↔signer; fixed egress for venue/chain/providers.
- **Command:** `terraform validate`; matrix review.
- **Pre-impl failing check:** no network module / connection matrix exists.
- **Minimal step:** author network module + matrix; every connection states fail-open/closed.
- **Passing result:** validated network; signer has no generic public endpoint; API has no
  signing path.
- **Security review:** confirm gateway reachable when API/frontend down; shared-failure-domain
  disclosure recorded.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** network doc + validate.

## Group 16 — Provider candidate matrices `[6A.1]` `[PROVIDER research]` (Correction 8)

- **Read:** `apps/api/app/**` eligibility/screening/email/push adapter interfaces (Plan 4).
- **Write:** `docs/live-trading/plan6-providers-eligibility.md`, `-screening.md`, `-email.md`,
  `-push.md` (new) — ≥3 candidates each where the market permits.
- **Interface:** evaluation columns per charter §14; fail-closed (eligibility/screening) vs
  degrade-visible (email/push); per-env credentials.
- **Command:** N/A (research); cite provider docs/SLAs.
- **Pre-impl failing check:** no matrices exist; no provider approved.
- **Minimal step:** author matrices + recommendation; **no adapters, no accounts.**
- **Passing result:** reviewable matrices; **selection remains unapproved** (sequence step 4).
- **Security review:** webhook signing, data residency, DPA, subprocessors captured.
- **Commit boundary:** one docs commit per category. **Rollback:** revert. **Evidence:** four
  matrices.

## Group 17 — Observability/SLO specifications `[6A.1]` `[CODE]`

- **Read:** charter §17; `apps/api/app/main.py` health endpoints.
- **Write:** `docs/live-trading/plan6-observability.md` (new) + `infra/modules/monitoring/*.tf`
  (`[proposed]`).
- **Interface:** the full metric list (charter §17), each with SLO/warning/critical/recipient/
  escalation/runbook/redaction.
- **Command:** `terraform validate` on monitoring module.
- **Pre-impl failing check:** no SLO spec / monitoring module exists.
- **Minimal step:** author spec + module (dashboards/alerts declared, not applied).
- **Passing result:** validated module; redaction rules match Group 3.
- **Security review:** no classified values in metric labels/logs.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** spec + validate output.

## Group 18 — CSP report-only and enforcement plan `[6A.1 author + local verify]` (Correction 5)

- **Read:** `apps/app/public/_headers`, `apps/web/public/_headers`, `apps/app/e2e/*`,
  `apps/web/test/*`.
- **Write:** environment-specific policies in `_headers` (report-only first), a `[proposed]`
  reporting endpoint config, `docs/live-trading/plan6-csp.md`.
- **Interface:** directives per charter §15 (`default-src, script-src, style-src, connect-src`
  env-aware, `img-src, font-src, frame-src, frame-ancestors, worker-src, object-src, base-uri,
  form-action, manifest-src, upgrade-insecure-requests`, reporting); no wildcards/`unsafe-eval`.
- **Command:** `apps/app $ npm run build && npx playwright test`; `apps/web $ npm run build && npx vitest run`;
  source-inventory grep.
- **Pre-impl failing check:** current `_headers` lack `script-src/style-src/connect-src/...`;
  an inventory test asserting all sources are enumerated fails.
- **Minimal step:** author report-only policy + source inventory; verify both builds + E2E + a11y
  locally under the policy. **Staging report-only→enforce is Group 24 (6A.2).**
- **Passing result:** local builds/E2E/a11y pass under the authored enforced policy; inventory
  complete.
- **Security review:** any `unsafe-inline` documented + mitigated; enumerated origins justified.
- **Commit boundary:** one commit. **Rollback:** revert `_headers`. **Evidence:** policy + green
  local build/E2E/a11y logs.

## Group 19 — Isolated Next/PostCSS remediation `[separate branch]` `[CODE]` (Correction 6)

- **Read:** `apps/app/package.json`, `apps/web/package.json`, charter §16.
- **Write:** on **`live-trading/plan-6a-dependency-remediation` (from the approved Plan 5
  head, NOT on plan-6a)** — bump `next` + transitive `postcss`.
- **Interface:** `next@16.2.12` (semver-major) or a minimal non-major `postcss` override if
  viable. **Account for lockfile + generated output (audit item 12):** `apps/app/package-lock.json`
  and `apps/web/package-lock.json` changes are reviewed as part of the diff; if the client
  schema or any generated artifact shifts, re-run `check:drift`; the rollback reverts the
  lockfiles too.
- **Command:** `npm ci`; `npm audit --omit=dev`; `npm run build`; `npx vitest run`;
  `npx playwright test`; axe; `npm run scan:secrets`; `check:drift`; static-export verification.
- **Pre-impl failing check:** `npm audit --omit=dev` exits 1 (3 High PostCSS advisories).
- **Minimal step:** upgrade on the isolated branch; commit the lockfile changes; run the full
  verification set.
- **Passing result:** audit clean OR documented incompatibility; lockfiles updated + reviewed;
  drift in sync; both builds + E2E + a11y green.
- **Security review:** no runtime/behavior regression; advisories resolved; lockfile diff has
  no unexpected transitive additions.
- **Commit boundary:** isolated branch; **explicit merge-approval into plan-6a — no auto-merge.**
- **Rollback:** abandon branch / revert merge **including lockfiles**.
- **Evidence:** audit before/after, lockfile diff, drift check, build/E2E/a11y logs; final
  status **merged / rejected / deferred-with-signed-waiver**.

## Group 20 — CI deployment and rollback design `[6A.1 design]` `[CODE]`

- **Read:** `.github/workflows/contracts.yml` (authored-not-executed Railway deploy job).
- **Write:** `.github/workflows/deploy.yml` (`[proposed]`, guarded, manual approval env) +
  `docs/live-trading/plan6-deploy-rollback.md`.
- **Interface:** environment-scoped deploy + one-step rollback; mainnet-disabled default; no
  auto-deploy to production.
- **Command:** `act`/workflow lint (dry) — **no real deploy in 6A.1** (deploy dry-run is Group 23/6A.2).
- **Pre-impl failing check:** no controlled deploy/rollback workflow exists (only authored-not-executed job).
- **Minimal step:** author guarded workflow + rollback procedure.
- **Passing result:** workflow lints; requires manual approval + environment protection.
- **Security review:** deploy creds least-priv; wrong-env deploy prevented; approvals enforced.
- **Commit boundary:** one commit. **Rollback:** revert workflow. **Evidence:** workflow + design doc.

## Group 21 — Terraform validation/security/policy/cost checks `[6A.1]` `[CODE]` (audit items 5 + 14)

- **Read:** all of `infra/`.
- **Write:** `infra/Makefile`/CI job (`[proposed]`) running the full control set +
  `docs/live-trading/plan6-cost-and-destructive-actions.md` (new).
- **Interface (item 5):** Terraform **version constraint** + **provider version locks** +
  committed **`.terraform.lock.hcl`** + **pinned module sources**; `terraform fmt -check`;
  `terraform validate`; **lint** (`tflint`); **static security scan** (`tfsec`, `checkov`);
  **policy checks** (`conftest`/OPA policy set, e.g. deny public signer ingress, deny
  `roles/owner`, require `prevent_destroy` on stateful resources); **`infracost`**;
  **sanitized plan artifacts** (plan output redacted of any secret/sensitive value before
  it becomes a review artifact); **explicit review of every destructive action**; and a
  **prohibition on auto-applying a saved plan after its inputs or the commit change** — the
  saved plan is bound to a commit hash and a fresh `plan` is required if the tree/inputs
  drift (enforced in the 6A.2 apply gate, Group 23).
- **Cost + destructive controls (item 14, feeds the Group 22 review package):** estimated
  **monthly testnet-staging cost by resource**; **cost range + assumptions**; **budget
  alerts**; **quota requirements**; **resources that incur cost while idle**;
  **destruction/replacement risks**; an **enumerated list of every proposed destructive
  Terraform action**; and the **explicit approval-before-creation** gate.
- **Command:** `cd infra/envs/testnet-staging && terraform init -backend=false && terraform validate && tflint && tfsec . && checkov -d . && conftest test . && infracost breakdown --path . && terraform plan -refresh=false -out=plan.tfplan` (plan sanitized before sharing; **no apply**).
- **Pre-impl failing check:** `terraform plan`/policy/cost cannot run until modules exist (Groups 4–17).
- **Minimal step:** wire the checks; produce a **sanitized plan** + cost breakdown + destructive-action list.
- **Passing result:** fmt/validate/tflint/tfsec/checkov/conftest clean; committed lock file;
  a reviewable **sanitized plan** + per-resource cost + destructive-action inventory; **zero
  resources applied.**
- **Security review:** High findings triaged; plan shows no public signer ingress; no secret
  in the plan artifact; every destructive action listed for approval.
- **Commit boundary:** one commit. **Rollback:** revert. **Evidence:** sanitized plan + lint/
  scan/policy/cost outputs + destructive-action inventory.

## Group 22 — 6A.1 review package `[6A.1]` `[CODE]`

- **Read:** all Group 1–21 artifacts.
- **Write:** `docs/live-trading/plan6a1-review-package.md` (new) — index of the plan, resource
  inventory, security evidence, unresolved decisions, and the **full cost + destructive-action
  package (audit item 14):** estimated monthly testnet-staging cost by resource, cost range +
  assumptions, budget alerts, quota requirements, idle-cost resources, destruction/replacement
  risks, the enumerated destructive-action list, and the explicit **approval-before-creation**
  requirement.
- **Interface:** links every 6A.1 artifact + the §22 decision requests + the sanitized plan.
- **Command:** N/A (assembly).
- **Pre-impl failing check:** no consolidated review package exists.
- **Minimal step:** assemble the package; enumerate what approval unlocks (6A.2).
- **Passing result:** a single reviewable package sufficient to approve/deny 6A.2.
- **Security review:** confirm no secret/value leaked; confirm STOP conditions surfaced.
- **Commit boundary:** one docs commit. **Rollback:** revert. **Evidence:** the review package.
- **GATE:** **6A.2 does not begin until this package + the Terraform plan are approved.**

## Group 23 — Gated 6A.2 provisioning procedure `[6A.2]` `[INFRA]` (UNAPPROVED)

- **Read:** approved Group 22 package + Terraform plan.
- **Write:** provisioning runbook `docs/live-trading/plan6a2-provisioning.md`; apply the
  **approved** plan only.
- **Interface:** `terraform apply` of the exact approved plan; per-env, testnet-staging only.
- **Command:** `cd infra/envs/testnet-staging && terraform apply <approved-plan>`.
- **Pre-impl failing check:** apply is **blocked** until explicit approval of the plan +
  inventory (charter Correction 4/7).
- **Minimal step:** apply approved plan; create managed PostgreSQL, IAM, secrets, monitoring.
- **Passing result:** resources match the approved plan exactly; drift = 0.
- **Security review:** post-apply IAM/network audit; no public signer ingress; secrets in
  Secret Manager only.
- **Commit boundary:** provisioning evidence commit (docs). **Rollback:** `terraform destroy`
  of the staging env. **Evidence:** apply log + resource IDs + post-apply audit.

## Group 24 — Deployment verification (+ staging CSP enforce) `[6A.2]` `[INFRA][EXT-VERIFY]`

- **Read:** Group 18 CSP policy; Group 20 deploy workflow.
- **Write:** verification records; flip staging CSP report-only→enforce.
- **Interface:** deploy API/worker + frontends to testnet-staging; enforce CSP; collect
  violation reports.
- **Command:** guarded `deploy.yml` to staging; `curl` staging health; run Playlist E2E vs
  staging; observe CSP violations.
- **Pre-impl failing check:** staging environment unverified before deploy.
- **Minimal step:** deploy; enforce CSP; verify health + E2E + zero unjustified CSP violations.
- **Passing result:** staging healthy; enforced CSP with no unjustified violations; **no
  signer trading, no external deposit.**
- **Security review:** headers present in served responses; reporting/alerts live.
- **Commit boundary:** verification docs commit. **Rollback:** redeploy previous revision.
- **Evidence:** deploy IDs, health results, E2E logs, CSP violation report.

## Group 25 — Backup/restore drill `[6A.2]` `[OPS]`

- **Read:** Group 13 plan.
- **Write:** drill record `docs/live-trading/plan6a2-backup-drill.md`.
- **Interface:** backup → restore to scratch → verify schema/data; measure RPO/RTO.
- **Command:** provider backup + `alembic current` on the restored instance
  (`== live11walletbind01`).
- **Pre-impl failing check:** no restore has been demonstrated on managed PostgreSQL.
- **Minimal step:** run the drill; measure timings.
- **Passing result:** successful restore; RPO/RTO within targets; head verified.
- **Security review:** restored data access controlled; scratch instance destroyed after.
- **Commit boundary:** drill docs commit. **Rollback:** destroy scratch instance. **Evidence:**
  drill log + timings.

## Group 26 — Plan 6A completion evidence `[6A.1 + 6A.2]` `[CODE]`

- **Read:** all Group 1–25 artifacts.
- **Write:** `docs/live-trading/plan6a-approval-of-record.md` (new).
- **Interface:** full evidence bundle — deployment inventory; env/secrets registry;
  data-classification; Terraform plan + apply audit; environment isolation; compute/DB/region
  comparisons + recommendations; signer threat model; PostgreSQL gate on PG16; role/pooling;
  backup drill; IAM/network; provider matrices; observability; **staging enforced CSP**;
  dependency-remediation disposition (merged/rejected/waived); baseline-failure fix-or-waiver;
  branch point + single Alembic head + PostgreSQL migration evidence.
- **Command:** re-run cross-cutting checks (charter §20) from the 6A head.
- **Pre-impl failing check:** no 6A approval-of-record exists.
- **Minimal step:** assemble; confirm every 6A.1 + 6A.2 end-state met with real evidence.
- **Passing result:** signed 6A approval-of-record; **6B may branch from this head.**
- **Security review:** independent review of the full 6A change set.
- **Commit boundary:** final docs commit. **Rollback:** n/a (record). **Evidence:** the
  approval-of-record with all linked artifacts.

---

## Boundary summary

- **6A.1 (this plan, awaiting approval to execute):** Groups 1–22 + 19 (isolated branch) —
  design, matrices, Terraform authored + validated + **planned (no apply)**, PostgreSQL gate
  on a **local/CI** PostgreSQL, CSP authored + locally verified. **No cloud resource, secret,
  DNS, DB, or provider account created.**
- **6A.2 (separate approval after 6A.1 plan review):** Groups 23–25 — controlled `apply`,
  deployment verification, staging CSP enforcement, backup drill.
- **6A approval-of-record:** Group 26, after both.

## Explicit stop

No `live-trading/plan-6a` branch has been created. Plan 6A.1 execution will not begin until
this implementation plan is approved. Plan 6A.2 will not begin until the 6A.1 Terraform plan
and resource inventory are separately approved. No mainnet transaction occurs in Plan 6; all
Plan 3/4/5 external gates remain `BLOCKED_REQUIRED`.
