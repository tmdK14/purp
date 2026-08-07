# `infra/` — Plan 6A.1 Terraform (DESIGN ONLY, NO APPLY)

This tree is the **reviewable Infrastructure-as-Code design** produced for Plan 6A.1.
It is authored, not executed. `terraform` is not installed in the authoring
environment; `fmt`/`validate`/`plan` and every scanner run in a tool-provisioned CI
(see `toolchain.md`). Nothing here has created, modified, imported, or destroyed a
cloud resource.

## Hard rules (do not violate)

1. **NO APPLY in 6A.1.** Terraform is always invoked with
   `terraform init -backend=false`. No remote state is touched. `terraform apply`
   and `terraform import` are never run. A `conftest`/CI guard fails if a
   state-mutating command appears in any 6A.1 workflow.
2. **NO secret values, ever.** The `secrets` module declares secret *containers /
   metadata only*. No `secret_data`, no plaintext, no secret version with payload is
   written anywhere in this tree, in tfvars, or in state.
3. **LOCAL modules only.** Every `source` is a relative path
   (`../../modules/<name>`). No remote or unpinned Git module references. If a remote
   module is ever introduced it must be pinned to an exact tag **and** commit SHA
   (enforced by `policy/module_sources.rego`).
4. **`prevent_destroy` on every durable/stateful resource.** State bucket, KMS keys,
   PostgreSQL instance, backups, and durable log sinks/buckets carry
   `lifecycle { prevent_destroy = true }`.
5. **Least privilege IAM.** No `roles/owner`, no wildcard members/roles, workload
   identity for service-to-service auth (enforced by `policy/iam_least_privilege.rego`).
6. **Signer has no public ingress.** Private + mTLS only; the emergency gateway is an
   independent origin (enforced by `policy/signer_private.rego`).
7. **Mainnet disabled by default.** `prod-mainnet-disabled` defaults
   `mainnet_enabled = false`. There is no `future-mainnet-enabled` directory in 6A.

## Directory layout

```
infra/
  README.md                 # this file
  versions.tf               # required_version + required_providers (constraints)
  backend.tf                # COMMENTED GCS backend; -backend=false in 6A.1
  toolchain.md              # pinned tool versions + exact check commands
  cost-model.md             # testnet-staging monthly estimate + destructive-action gate
  modules/                  # LOCAL, reusable modules (reviewable resource definitions)
    bootstrap-state/        # remote-state GCS bucket (6A.2-gated bootstrap)
    project-services/       # enable required GCP service APIs
    network/                # VPC, private subnet, serverless VPC connector, NAT
    iam/                    # least-privilege service accounts + bindings
    kms/                    # KMS keyring + KEK custody metadata (CMEK, gated)
    secrets/                # Secret Manager CONTAINERS/metadata only (no values)
    postgres/               # Cloud SQL PostgreSQL 16 (prevent_destroy)
    compute/                # platform-parameterized service hosting (not pre-selected)
    lb-ingress/             # internal LB for signer; independent origin for gateway
    dns-tls/                # managed DNS zone + managed TLS certs
    cloudflare/             # Cloudflare Pages projects + DNS (purp-app, purp-win)
    monitoring/             # uptime checks + SLO dashboards
    logsink/                # log export sink + durable log bucket (prevent_destroy)
    alerting/               # notification channels + alert policies
    backup/                 # backup vault / scheduled backups (prevent_destroy)
    budget/                 # billing budget + threshold alerts
  envs/
    local/                  # loopback/dev composition (inert)
    test/                   # CI/integration composition
    testnet-staging/        # the cost-modeled, plan-validated target env
    prod-mainnet-disabled/  # mainnet_enabled = false by default (Plan 7 concern)
  policy/                   # conftest/OPA rego guardrails
```

## Why a separate `bootstrap-state` module

Terraform remote state lives in a GCS bucket that must exist *before* any env can use
the GCS backend. That bucket is **not** created by a hidden `init` script; it is a
first-class, separately reviewable resource in `modules/bootstrap-state`. Its creation
is a **6A.2-gated destructive/creative action** (see `cost-model.md`). Until then, all
envs init with `-backend=false` and use local state that is never committed.

Bootstrap sequence (deferred to 6A.2, after human approval):
1. Review + approve `modules/bootstrap-state` plan.
2. Apply `bootstrap-state` once, with local state, to create the bucket.
3. Uncomment the GCS backend in `backend.tf`, set the per-env `prefix`.
4. `terraform init -migrate-state` to move local state into the bucket.
5. All subsequent envs use the remote backend.

## What is intentionally NOT decided here

Per the execution manifest's human-decision boundaries, these remain
`BLOCKED_REQUIRED` and are surfaced as variables with safe/inert defaults, **not**
hardcoded selections: compute platform, hosting region, PostgreSQL host, signer
custody mechanism, CMEK enablement, provider selection, and every destructive
Terraform action. This design encodes the *shape*; a named human owner selects the
values at the 6A.2 gate.
