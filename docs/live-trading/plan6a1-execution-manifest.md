# Plan 6A.1 — Execution Manifest

First commit on `live-trading/plan-6a`. Pins the execution boundary for the approved
Plan 6A.1 (design + validated plan, **no apply**). Groups 1–22 only; Groups 23–26 are
NOT started (except assembling the Group 22 review package). No cloud resource may be
created, modified, imported, or destroyed.

## Branch + tree pins

- **Branch:** `live-trading/plan-6a`
- **Branch point:** `87570acd44ad84e4dd91342a5376a99ff3cadd53` (the approved Plan 6
  documentation head).
- **Working-tree state at branch creation:** clean (`git status --porcelain` empty).
- **Alembic head:** `live11walletbind01` (single head; verified `alembic heads`).
- **Isolated dependency branch:** `live-trading/plan-6a-dependency-remediation` created
  from **`bf58b4030f8f3c242929eb82f0b2518b9d9bc624`** (approved Plan 5 head). It stays
  separate and **must not be merged into `plan-6a` without explicit approval.**

## Environment-capability disclosure (honest blockers)

This execution environment has **node 24 + npm 11 + Python 3.14 (`apps/api/.venv`)** but
does **NOT** have `terraform`, `tflint`, `tfsec`/`trivy`, `checkov`, `conftest`,
`infracost`, `docker`, or `gcloud` installed, and has **no cloud credentials**.

Consequences (per the "document the blocker, do not work around by provisioning" rule):
- **Runnable here (real evidence):** all documentation; the log-redaction red-green cycle
  (Python); the dependency-remediation branch verification (npm builds/tests/Playwright/
  axe/scans); baseline-failure investigation (pytest); CSP authoring + local frontend
  builds/Playwright/axe.
- **Authored here, execution deferred to a tool-provisioned CI/reviewer environment
  (exact commands pinned below):** `terraform fmt/validate/plan`, `tflint`, `tfsec`/
  `trivy`, `checkov`, `conftest`, `infracost`; the PostgreSQL 16 integration lane (needs a
  real PostgreSQL — CI already provides one in `.github/workflows/contracts.yml`).
- **Blocked entirely (no credentials; recorded as a task blocker):** authenticated
  read-only cloud/provider discovery (Railway/Cloudflare/Render/GCP). Only **public,
  unauthenticated reachability probes** (`curl`) are performed here; authenticated
  discovery is a named follow-up requiring read-only credentials.

Nothing below is marked complete on the basis of an unrun tool.

## Terraform version + provider pins (selection procedure where a pin needs a tool)

Because `terraform` is not installed here, exact patch pins are finalized by
`terraform providers lock` in the tool environment; this manifest fixes the constraints
and the selection procedure (allowed form per the charter).

- **Terraform:** `required_version = "~> 1.9"` (pin exact patch, e.g. `1.9.x`, via the
  committed `.terraform.lock.hcl` generated in CI).
- **Providers (candidate constraints; exact versions locked in CI):**
  `hashicorp/google ~> 6.0`, `hashicorp/google-beta ~> 6.0`, `cloudflare/cloudflare ~> 4.0`,
  `hashicorp/random ~> 3.6`, `hashicorp/time ~> 0.12`.
  - **Authoritative compatibility source:** the Terraform Registry provider docs for the
    exact resources used.
  - **Selection test:** `terraform init && terraform validate && terraform plan
    -refresh=false` clean in `infra/envs/testnet-staging`.
  - **Decision owner:** Ops owner (role placeholder — **BLOCKED_REQUIRED** until a named
    human owner exists; not invented here).
  - **STOP condition:** a provider major bump that breaks a module interface → stop, record
    a decision report, do not force.
- **Committed lock file:** `.terraform.lock.hcl` (multi-platform hashes) committed once
  generated in CI; a repo check fails if it is missing or stale.

## IaC tool versions (pinned toolchain; exact patch locked in CI)

`infra/toolchain.md` will pin: `tflint ~> 0.53`, **`trivy ~> 0.55` (maintained replacement
for the now-archived `tfsec`; policy set preserved)**, `checkov ~> 3.2`, `conftest ~> 0.56`,
`infracost ~> 0.10`. Authoritative source = each tool's GitHub releases; exact patch pinned
in the CI workflow. STOP if a tool cannot run the required policy set.

## Terraform module source pins (no floating/unpinned refs)

**All modules are LOCAL** (`source = "../../modules/<name>"`), pinned by this repository's
commit — **no remote or unpinned Git module references are used.** If any remote module is
ever introduced it must be pinned to an exact tag **and** commit SHA (forbidden-unpinned
policy in `conftest`).

## Proposed module names (`infra/modules/`)

`bootstrap-state`, `project-services`, `network`, `iam`, `kms`, `secrets`, `postgres`,
`compute` (candidate sub-variants), `lb-ingress`, `dns-tls`, `cloudflare`, `monitoring`,
`logsink`, `alerting`, `backup`, `budget`. Each declares **reviewable proposed resources**
(not empty scaffolding).

## Module input/output interfaces (summary; full in each module + Group docs)

- `bootstrap-state`: in `{project_id, location, bucket_name, retention_days, cmek_key?}`;
  out `{bucket, state_prefix_convention}`. `prevent_destroy=true`.
- `network`: in `{project_id, region, name}`; out `{vpc, private_subnet, connector}`.
- `iam`: in `{project_id, service_accounts[], bindings[]}`; out `{sa_emails{}}`; deny
  `roles/owner`.
- `kms`: in `{project_id, location, keyring, keys[]}`; out `{key_ids{}}`. `prevent_destroy=true`.
  **Custody metadata only — no VSK/DEK material.**
- `secrets`: in `{project_id, secret_names[]}`; out `{secret_ids{}}`. **Metadata only; no
  secret values, no versions with data.**
- `postgres`: in `{project_id, region, version="16", tier, ha, pitr}`; out
  `{instance, connection_name, roles}`. `prevent_destroy=true`.
- `compute`: in `{platform, image, mtls, private_ingress, egress_static}`; out `{service_url_private}`.
- `monitoring`/`logsink`/`alerting`/`backup`/`budget`: SLO + sink + alert + backup + budget
  interfaces per Groups 17/13/21.

## Environment-directory structure

`infra/envs/{local, test, testnet-staging, prod-mainnet-disabled}/main.tf`. The
`future production/mainnet-enabled` environment is **absent/inert in 6A** (a Plan 7
concern). Each env composes local modules with per-env variables (charter §8 isolation).

## Exact test commands (evidence-producing)

- Log redaction (runs here): `apps/api $ .venv/Scripts/python.exe -m pytest app/tests/test_log_redaction_plan6a.py -q`.
- PostgreSQL lane (CI/tool env): `apps/api $ DATABASE_URL=postgresql://…:5432/… .venv/Scripts/python.exe -m pytest app/tests/postgres_release_gate.py -q` (real PostgreSQL 16).
- Terraform (CI/tool env): `cd infra/envs/testnet-staging && terraform fmt -check && terraform init -backend=false && terraform validate && tflint && trivy config . && checkov -d . && conftest test . && infracost breakdown --path . && terraform plan -refresh=false -out=plan.tfplan`.
- Dependency branch (runs here, on `plan-6a-dependency-remediation`): `npm ci && npm audit --omit=dev && npm run build && npx vitest run && npx playwright test && npm run scan:secrets && npm run check:client-drift`.
- CSP local (runs here): `apps/app $ npm run build && npx playwright test`; `apps/web $ npm run build && npx vitest run`.
- Baseline failures (runs here): `apps/api $ .venv/Scripts/python.exe -m pytest app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates -q`.

## Evidence paths

Group docs under `docs/live-trading/plan6a1-*.md` and `plan6-*.md`; Terraform under
`infra/`; tests under `apps/api/app/tests/` and existing frontend test dirs; the
consolidated `docs/live-trading/plan6a1-review-package.md` (Group 22).

## No-apply enforcement

- Terraform is always invoked with `terraform init -backend=false` in 6A.1; no remote
  state is touched; **no `apply`/`import` is run.**
- A `conftest`/CI guard **fails** if `terraform apply`, `terraform import`, or a
  state-mutating call appears in any 6A.1 workflow.
- A saved plan is bound to `{git_commit, terraform_lock_hash, tfvars_hash,
  module_source_hashes}`; any change requires a **new** plan; a stale plan is never
  eligible for a later apply (enforced at the 6A.2 gate, Group 23).
- The state-bucket **bootstrap** is a separately reviewable resource plan (its own module),
  **not** hidden inside an init script; its creation is a 6A.2-gated action.

## Log-redaction implementation + test locations (exact production files)

- **Production logging (API + worker):** `apps/api/app/v1/observability/logging.py`
  (`log_event`, `configure_logging`, `get_logger`) + `apps/api/app/v1/redaction.py`
  (`redact_secrets`, `redact_bounded_details`). Entry points: `apps/api/app/main.py`
  (uvicorn `app.main:app` + middleware setting `REQUEST_ID`) and `apps/api/start_worker.py`.
- **Services:** `services/signer/app/{entrypoint,main}.py`,
  `services/emergency-controller/app/entrypoint.py`,
  `services/emergency-gateway/app/entrypoint.py` (their logging paths are inspected in
  Group 3; any that log via stdlib get the shared redaction filter or a service-specific one).
- **New test:** `apps/api/app/tests/test_log_redaction_plan6a.py` — exercises the **real**
  `log_event` path (red-green), asserting the never-log set (private keys, DEK/KEK,
  session tokens, authorization headers, signed tx payloads, signature material,
  eligibility evidence, sanctions-match detail, provider webhook secrets, database
  credentials) is removed/irreversibly masked while normal operational fields survive.

## Baseline-failure handling procedure

Targets: `test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
and `::test_performance_series_never_interpolates`. Procedure: (1) reproduce with the exact
command above; (2) root-cause in the public performance-series code; (3) **preferred:** fix
+ add regression test + rerun the full backend suite; (4) **fallback:** author a waiver
proposal (exact tests, reproducible command, root cause, affected endpoint, production
impact, why separate from live trading, owner role, expiry, reconsideration conditions).
**An automated agent cannot approve the waiver.** Zero unexplained release-test failures are
required by end of Plan 6D.

## Human-decision boundaries (blocking; not invented here)

Compute platform, hosting region, PostgreSQL host, signer custody, provider selection,
provider contracts, legal/compliance policy, CSP reporting destination, dependency risk
acceptance, destructive Terraform actions, Plan 6A.2 provisioning, and any mainnet action
remain **BLOCKED_REQUIRED** until approved by a named human owner. Research/recommendations
in Plan 6A.1 are **not** approval. No named owners or signatures are invented.

## Working method

TDD for code/tests; unsquashed reviewable commits; the dependency branch worked in
isolation; delegated-worker output is diff-reviewed and re-run before acceptance; security
review at each sensitive boundary (Terraform state/IAM, secrets, logging, signer custody,
networking, CSP, CI deploy controls, dependency remediation).
