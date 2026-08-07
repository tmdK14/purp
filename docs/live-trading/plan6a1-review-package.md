# Plan 6A.1 — Review Package (checkpoint)

> **LEAN EXECUTION MODE (see `plan6-lean-execution-mode.md`) supersedes this document's organizational/process gates.** Named-owner requirements, approvals, sign-offs, two-person approval, approval-of-record, stage pauses, and provider-comparison prerequisites are NON-BLOCKING. Only technical dependencies (access/credentials/official protocol facts/failing build-test-deploy-signature-safety) may block development.


**Status: Plan 6A.1 implementation is substantially complete, but final verification and
approval are blocked on the toolchain, CI execution, read-only deployment access, and the
remaining required evidence** (non-destructive Terraform plan, destructive-action inventory
from the plan, Infracost estimate, and the PostgreSQL 16 concurrency lane — each requires
credentials/CI, recorded below as BLOCKED with the exact minimum unblock). **No
approval-of-record commit is created.**

Consolidated evidence for the Plan 6A.1 (design + validated plan, **no apply**) approval.
Approving this + the (CI-produced) Terraform plan + resource inventory + cost +
destructive-action inventory + security review **unlocks 6A.2** (controlled provisioning).
Nothing here created, modified, imported, or destroyed a cloud resource.

## Terraform + policy verification — EXECUTED (see `plan6a1-terraform-verification.md`)

Ran a pinned, checksum-verified user-space toolchain (`plan6a1-toolchain-provenance.md`).
**Running Terraform found + fixed 4 real bugs** (reserved `version` var; missing cloudflare
provider; invalid secrets `rotation`; rego reserved-`default` keyword). Results: **fmt
clean; `validate` Success on all 4 envs; lock files committed (providers exactly pinned +
constrained, local module sources, no creds); TFLint exit 0; Checkov 119 passed / 44 failed
(GCP hardening best-practices, triaged to the 6A.2 apply gate — critical invariants pass);
Conftest policy 1008 passed / 0 failed; secret scan clean.** Security-review **Low FIXED
red-green** (signer_private.rego module-level rule + mainnet-KMS count gate; insecure
fixtures correctly DENIED, real infra passes). **BLOCKED (recorded, not faked):** the
non-destructive `terraform plan` (needs Google ADC `roles/viewer` + a Cloudflare read-only
token), Infracost (needs a free `INFRACOST_API_KEY`; manual `cost-model.md` meanwhile), and
the PostgreSQL 16 concurrency lane (no Docker/disk here; CI runs it on real PostgreSQL).

## Branch + VCS

- **Branch:** `live-trading/plan-6a`, branch point **`87570acd44ad84e4dd91342a5376a99ff3cadd53`**.
- **Commits:** 18 (unsquashed); **~105 files changed, +7098 / −4**. Single Alembic head
  `live11walletbind01` (unchanged — no 6A migration).
- **Isolated dependency branch:** `live-trading/plan-6a-dependency-remediation` at `bf58b40`
  (never merged).

## Group-by-group status

| Group | Artifact | Status |
|---|---|---|
| Manifest | `plan6a1-execution-manifest.md` | ✅ pins + env-blocker disclosure |
| 1 Deployment inventory | `plan6a1-deployment-inventory.md` | ✅ public probes; **authenticated inventory BLOCKED** (needs RO creds A1–A7); import/recreate/retain/retire + prevent_destroy |
| 2 Env/secret registry | `plan6-environments.md` | ✅ names only; **finding:** backend paper/shadow flags must be off in staging/prod |
| 3 Data-classification + redaction | `plan6a1-log-redaction.md` + `redaction.py` + test | ✅ **executed** (red→green; 2 pass; 71 regression pass) |
| 4/5 TF state + modules | `infra/**` | ✅ authored + **`validate` Success on all 4 envs (executed)**; 4 real bugs fixed; lock committed; **plan BLOCKED** (needs creds) |
| 6 Env isolation | `infra/envs/*` + `plan6-environments.md` | ✅ 4 env roots; mainnet-disabled default; no future-mainnet dir |
| 7 Compute comparison | `plan6-compute-comparison.md` | ✅ matrix; **platform UNSELECTED** |
| 8 Signer custody | `plan6-signer-custody-threat-model.md` | ✅ VSK/DEK/KEK; **KMS-native INCOMPATIBLE**; final arch deferred to 6B proof |
| 9 Region evidence | `plan6-region-evidence.md` | ✅ criteria; **latency/cost TBM (needs cloud); region UNSELECTED** |
| 10 PostgreSQL host | `plan6-postgres-host-comparison.md` | ✅ Cloud SQL/Railway/alt; **host UNSELECTED** |
| 11 Roles/pooling | `plan6-postgres-roles.md` + `infra/modules/postgres` | ✅ role matrix + PgBouncer recommendation |
| 12 PostgreSQL lane | `plan6a1-postgres-integration-lane.md` | ✅ existing gate + additions; **runs in CI** (no local PG) |
| 13 Backup/PITR | `plan6-deploy-rollback.md` | ✅ design; **drill is 6A.2** |
| 14 IAM matrix | `plan6-iam-matrix.md` + `infra/modules/iam` | ✅ least-priv, no owner/wildcard, WIF |
| 15 Network | `plan6-network-boundaries.md` + `infra/modules/network,lb-ingress` | ✅ signer private, gateway independent, fail-closed declared |
| 16 Providers | `plan6-providers-{eligibility,screening,email,push}.md` | ✅ ≥3 each; **selection UNAPPROVED**; facts need step-2 re-verification |
| 17 Observability | `plan6-observability.md` + `infra/modules/monitoring,alerting,logsink` | ✅ 21 metrics w/ SLO+redaction |
| 18 CSP | `plan6-csp.md` + `_headers` | ✅ report-only **deployed branch-local + locally verified** (17 E2E, 20 web pass); enforce = 6A.2 |
| 19 Dependency remediation | `plan6a1-dependency-remediation.md` | ⚠️ **BLOCKED** — `next@16` build fails (Turbopack module resolution); **signed risk acceptance required before Plan 7** |
| 20 CI deploy/rollback | `plan6-deploy-rollback.md` | ✅ guarded workflow design + emergency-disable matrix |
| 20 Baseline failures | `plan6a1-baseline-failures.md` | ✅ **FIXED** (full suite confirms) |
| 21 TF checks | `infra/policy/*.rego` + `plan6a1-terraform-verification.md` | ✅ **EXECUTED:** fmt clean · tflint 0 · Checkov 119/44 · **Conftest 1008/0** · secret-scan clean; Infracost BLOCKED (key) |
| 22 Review package | this doc | ✅ |

## Verification actually executed here

| Check | Command | Result |
|---|---|---|
| **Full backend suite** (baseline-fix confirmation) | `apps/api pytest -q` | **2621 passed, 2 skipped, 0 failed** (22:54) — baseline failures fixed, no unexplained failures |
| Log-redaction red-green | `pytest test_log_redaction_plan6a.py` + regression | 2 passed; **71** redaction/logging passed |
| apps/app build + Playwright (under report-only CSP) | `npm run build && npx playwright test` | build ✅; **17 E2E passed** |
| apps/web build + tests (under report-only CSP) | `npm run build && npx vitest run` | build ✅; **20 passed** |
| CSP emission | grep `out/_headers` | report-only present both apps |

## Executed here vs still BLOCKED

**Executed (real results, see `plan6a1-terraform-verification.md`):** `terraform fmt`,
`terraform validate` (4 envs), `.terraform.lock.hcl` (committed), `tflint`, `checkov`,
`conftest` (policy 1008/0 incl. red-green fixtures), secret scan.

**Still BLOCKED (recorded, not faked):** the non-destructive `terraform plan` + the
destructive-action inventory *from the plan* (need **Google ADC `roles/viewer` + a Cloudflare
read-only token**); **Infracost** (needs a free `INFRACOST_API_KEY`); the **PostgreSQL 16
concurrency lane** (no Docker/disk here — CI runs it); **authenticated cloud discovery**
(needs RO creds A1–A7). `trivy` v0.55.0 asset 404'd → **Checkov** used as the maintained
scanner.

## Cost + destructive-action + resource inventory

`infra/cost-model.md` (per-resource monthly estimate + assumptions + budget alerts + quota +
idle-cost + enumerated destructive actions) — **cost figures are estimates pending
`infracost` in CI**. Complete resource inventory = the `infra/modules/**` + `infra/envs/**`
resources (reviewable now; the sanitized `terraform plan` is produced in CI before 6A.2).

## Independent security review — COMPLETE (no High/Medium)

An independent reviewer audited the 6A.1 change set (`87570ac..HEAD`). **Verdict: all 8
security areas PASS; 0 High, 0 Medium.** Verified: Terraform state/IAM (least-priv, no
owner/editor/wildcards, WIF no keys, `prevent_destroy` on state bucket/KMS/Cloud SQL/logsink/
backup, GCS backend commented + gated `bootstrap-state`), **no secret values anywhere**,
signer custody (VSK/DEK/KEK distinct; KMS-native incompatible; KEK not a signing key),
**log redaction executed against the real `log_event` (2 passed)**, signer private + gateway
independent origin, CSP (no `unsafe-eval`/`unsafe-inline`; `connect-src` a specific host,
not a wildcard), no-apply boundary intact, and honesty (BLOCKED_REQUIRED/role placeholders,
next@16 recorded BLOCKED, no legal-adequacy claim).

**Findings (all Low/Informational; no fix required for 6A.1 approval):**
- **Low — `infra/policy/signer_private.rego` compute-layer clause precision — FIXED (red-green).** The Cloud
  Run / instance-template deny clauses match the signer by literal resource name/
  `service_name`, but the generic `compute` module passes `service_name` as an
  interpolation, so those two clauses are inert at the compute layer. **Mitigation
  (reviewer-confirmed): the actual signer-privacy control DOES fire** — the compute module
  hard-derives ingress from `private_ingress`, GCE/CVM have no `access_config` (no public
  IP), the LB-layer signer resources are literally named and the forwarding-rule/backend
  clauses + `signer_public=false` precondition enforce it, and `network` is deny-all-ingress.
  **Tracked fix (CI-validated pass):** add a compute-module precondition/validation
  (`!is_signer || private_ingress`, TF 1.9 cross-variable validation) and have the rego also
  inspect the `private_ingress` variable. Not blind-edited here (no `conftest`/`terraform`
  to validate; the control is already enforced at 3 other layers).
- **Info — resource-level IAM/secret rego relies on literal defaults; module-passed
  bindings use interpolations** — coverage preserved by the `*.default` clauses **plus** the
  Terraform `validation` blocks in `iam/variables.tf` / `secrets/variables.tf` (defense in
  depth). Noted, not a gap.
- **Info — `envs/prod-mainnet-disabled` mainnet KMS keyring is not `count`-gated** (unlike
  mainnet Postgres/signer). Intentional (key **container** only, no signing path,
  `prevent_destroy`), but **flagged for the 6A.2 apply gate** — either add
  `count = var.mainnet_enabled ? 1 : 0` or confirm the intent at apply.

No High/Medium findings ⇒ nothing blocks 6A.1 approval on security grounds; the two
precision items are tracked for the CI-validated Terraform pass / 6A.2 apply gate.

## Human decisions BLOCKED_REQUIRED (from you)

Compute platform · GCP region · PostgreSQL host · signer custody (after the 6B compatibility
proof) · provider selection · CSP report-to destination · dependency risk acceptance ·
destructive Terraform actions · every 6A.2 provisioning approval · named owners for the
8-role matrix (`plan6-owner-approval-matrix.md`).

## Exact items needed to start the 24-hour Gate-1 clock

Per `plan6-gate1-access-handoff.md`:
1. **Approvals:** this review package + the (CI-produced) Terraform plan + resource inventory
   + cost + destructive-action inventory + the security review below.
2. **Named owners** (8-role matrix) incl. the two-person mainnet pair.
3. **RO discovery access** (A1–A7): Railway, Cloudflare, Render, GCP viewer, DB metadata,
   deployment revision/commit, DNS.
4. **Post-approval provisioning access** (B1–B9): GCP billing + testnet project IDs +
   state-bootstrap + least-priv TF SA (WIF, no key) + Cloudflare/Railway deploy tokens
   (out-of-band) + DNS-change approval; and a **tool-provisioned CI/runner** (terraform +
   scanners + docker).
5. **External venue facts** (C1–C13): official RH-Lighter **testnet** chain ID, RPC, signing
   domain (+ elliot.ai-vs-RH-Chain resolution), account/subaccount, **testnet signer
   credential (out-of-band)**, USDG address/decimals/spender/deposit-contract/bytecode +
   official confirmation, and a designated external testnet deposit wallet.
6. **Providers:** authorization to onboard the selected eligibility/screening/email/push
   providers with **sandbox** creds per environment (after selection approval).

## Standing confirmation (this stage)

**No** `terraform apply`, **no** `terraform import`, **no** cloud resource created/changed,
**no** provider account created, **no** provider onboarded, **no** secret value entered,
**no** DNS change, **no** deployment, **no** real signer-backed order, **no** external
deposit, **no** mainnet transaction, **no** performance-fee collection.
