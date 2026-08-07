# Plan 6A.1 — Terraform + policy verification (EXECUTED)

Executed with the pinned user-space toolchain (`docs/live-trading/plan6a1-toolchain-provenance.md`;
Terraform 1.9.8, TFLint 0.53.0, Conftest 0.56.0, Infracost 0.10.39, Checkov 3.2.533, all
checksum-verified). **No `apply`, no `import`, no remote state, no cloud resource.** Every
`terraform init` used `-backend=false`.

## Real bugs found + fixed by actually running Terraform (would not validate before)

1. `modules/postgres/variables.tf` — variable named **`version`** (a reserved module
   meta-argument) → renamed `pg_version` (+ all refs + env callers). Root cause of the
   "Invalid registry module source address" error.
2. `modules/cloudflare` — missing `required_providers` → Terraform defaulted to the
   nonexistent `hashicorp/cloudflare`. Added `versions.tf` with `cloudflare/cloudflare`.
3. `modules/secrets/main.tf` — emitted a `rotation` block without the schema-required
   `topics` → removed the block (rotation cadence is operational metadata, per the env
   registry).
4. `policy/iam_least_privilege.rego:51` — `input.variable.bindings.default[_]` used the
   reserved `default` keyword as a bareword → `["default"]`. (Caught by Conftest.)

## 1. Format + validation matrix

| Directory | Command | Exit | Result |
|---|---|---|---|
| `infra` (recursive) | `terraform fmt -recursive -check` | 0 | clean (after auto-fmt of 5 files) |
| `infra/envs/local` | `init -backend=false` + `validate` | 0 | **Success! valid** |
| `infra/envs/test` | `init -backend=false` + `validate` | 0 | **Success! valid** |
| `infra/envs/testnet-staging` | `init -backend=false` + `validate` | 0 | **Success! valid** |
| `infra/envs/prod-mainnet-disabled` | `init -backend=false` + `validate` | 0 | **Success! valid** |

Modules are validated transitively via each env root (init installs + validate checks them).
No `future-mainnet-enabled` root exists (mainnet stays hard-disabled + count-gated).

## 2. Provider lock file

`.terraform.lock.hcl` present + committed in all 4 env roots. Providers **exactly pinned**
with constraints (no unconstrained): `cloudflare 4.52.8 (~>4.0)`, `google 6.50.0 (~>6.0)`,
`google-beta 6.50.0 (~>6.0)`, `random 3.9.0 (~>3.6)`, `time 0.14.0 (~>0.12)`; 69 `h1:`/`zh:`
hashes each. **Module sources are all LOCAL** (`../../modules/*`) — no floating Git branch/
tag. No credentials in any lock file. (Multi-platform hash addition via `terraform providers
lock -platform=linux_amd64,…` is a CI step — blocked locally by disk space; the committed
lock has the current-platform hashes + h1 zip hashes.)

## 3. TFLint

`tflint --recursive` → **exit 0** (pass). Warnings only: style-level "missing version
constraint / required_version in module" hints — non-blocking.

## 4. Checkov (maintained IaC scanner; Trivy asset 404'd)

`checkov -d infra --framework terraform` → **119 passed, 44 failed**. The **critical
invariants PASS** (no public signer, no owner/wildcard IAM, no secrets, prevent_destroy).
The 44 are GCP hardening best-practices (grouped): `CKV_GCP_32` (public IP/default SA ×6),
`CKV_GCP_43` (KMS rotation ×4), Cloud SQL flags/SSL (`CKV_GCP_6/51-54/57/108-111/79` ×~20),
bucket logging (`CKV_GCP_62`), etc. **Disposition:** triaged as testnet-staging hardening —
to be fixed or explicitly accepted (with rationale) by the Security owner at the 6A.2 apply
gate; **not** blockers for the 6A.1 *design* (they harden runtime settings that don't exist
until 6A.2). Full list in the Checkov JSON artifact (regenerate: `checkov -d infra -o json`).

## 5. Conftest policy suite (our security invariants)

`conftest test <real .tf> --parser hcl2 -p infra/policy` → **1008 tests, 1008 passed, 0
failures.** Proves: signer no public ingress, no `allUsers`/`allAuthenticatedUsers`, no
owner/editor IAM, testnet/mainnet state separation, per-env SAs, mainnet-disabled-by-default,
no secret values in Terraform, stateful `prevent_destroy`, DB not public, gateway separate
from signer, API no signing route, KMS metadata/design-only, mainnet resources uncreatable in
6A.1.

### Security-review Low FIXED (red-green)

- **`signer_private.rego`** strengthened with a **module-level rule** (the resource-level
  rules were inert for the interpolated compute module): a compute module composed as the
  signer must set `private_ingress = true`.
- **mainnet-KMS keyring count gate** added in `envs/prod-mainnet-disabled` (`count =
  var.mainnet_enabled ? 1 : 0`).
- **Red fixtures** (`infra/policy/fixtures/`): `signer_public_fixture.tf` (public signer) and
  `mainnet_enabled_fixture.tf` (mainnet-on-default). `conftest` over the fixtures → **2
  failures (correctly DENIED)**; over the real infra (fixtures excluded) → **0 failures**.

## 6. Secret scan

`checkov --framework secrets` + grep over `infra/` + `.github/` (excluding gitignored
`.terraform/`): **no secret value, no plaintext key, no DSN-with-password.** Only guardrail/
validation/README references to the *word* `secret_data`. Terraform variables/state/plan/docs
contain no secret.

## 7. Non-destructive plan — BLOCKED (recorded, not faked)

`terraform plan -refresh=false` (synthetic non-secret vars) → **BLOCKED**:
- **Google provider:** `could not find default credentials … run 'gcloud auth
  application-default login'`.
- **Cloudflare provider:** `must provide exactly one of "api_key", "api_token" …`.

**Minimum read-only access to produce a plan:** Google **Application Default Credentials with
`roles/viewer`** on the testnet project + a **Cloudflare read-only API token** (Pages:Read,
DNS:Read). Added to the access handoff. **No plan artifact exists yet** → the
destructive-action inventory generated *from the plan* is likewise **BLOCKED** (see §9).

## 8. Infracost — BLOCKED (recorded)

`infracost breakdown` → **`INFRACOST_API_KEY is not set`** (Infracost's cloud pricing API
requires a free key). **Blocked** pending an approved Infracost key (or self-hosted pricing).
The manual resource-by-resource estimate + assumptions is in `infra/cost-model.md` meanwhile.

## 9. PostgreSQL 16 integration lane — BLOCKED here (CI-covered)

No local PostgreSQL/Docker and disk at 99% (2.2 GB free) → **not runnable here** without
risking the workspace. CI (`.github/workflows/contracts.yml`) already runs
`alembic upgrade head && alembic check` + `postgres_release_gate.py` on **PostgreSQL** (a
real DB service). Exact local/CI command:
`PURP_TEST_POSTGRES_DSN=postgresql://…:5432/… pytest app/tests/postgres_release_gate.py -q`.
(The full backend suite — which includes the SQLite-lane unit tests — passed 2621/0 this run;
the PostgreSQL concurrency gate is the CI-only lane.)

## Plan-binding manifest (for any future saved plan)

No 6A.1 plan is eligible for 6A.2 apply. Any plan generated after 6A.2 approval, in the
authenticated environment, must be **re-reviewed** and is bound to:

| Field | Value (at this commit) |
|---|---|
| Git commit | (the commit that adds this doc; see `git rev-parse HEAD`) |
| Terraform version | 1.9.8 |
| `.terraform.lock.hcl` sha256 (testnet-staging) | `8b6f683e8e7b62e353f912ae53df95fc553030964a91215c8aa1742e9bc5b004` |
| testnet-staging `main.tf` sha256 | `f5ebeb3ac8359b73631be7fa1e075fb4b8c92eda08d65b7ce41ad1500c83303d` |
| modules tree sha256 (all `modules/**/*.tf`) | `04088f2e3ddb6cc363b71f3c4dc177c9f91e7fe102c548da25f08d84fe3d0b27` |
| policy-bundle sha256 (all `policy/*.rego`) | `5685cc2fff60e9955c4d27e09e387c99c9730850576594c766a5aa693d7cc210` |
| input (tfvars) hash | N/A — synthetic vars only; real inputs supplied at 6A.2 |
| backend mode | local (`-backend=false`) |
| plan sha256 | N/A — plan BLOCKED (no credentials) |

**Any change to commit, lockfile, inputs, module sources, or policy invalidates the binding
and requires regeneration.** No saved plan from 6A.1 is automatically eligible for 6A.2.
