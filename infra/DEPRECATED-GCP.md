# DEPRECATED — GCP runtime infrastructure is retired

**Status: INACTIVE. Do not apply. Not on the active deployment path.**

Plan 6 moved to a lean architecture:

- **Custody + signing:** Privy Wallet Infrastructure (venue key never exported).
- **API + worker + PostgreSQL 16:** Railway.
- **Both frontends:** Cloudflare Pages (`purp-app`, `purp-win`) — already live.
- **Emergency gateway:** a narrow Cloudflare Worker (independent origin).

## What this means for `infra/`

- The GCS Terraform backend coupling was removed (`infra/envs/testnet-staging/backend.tf` deleted).
- The GCP compositions under `infra/envs/*` and the GCP modules under `infra/modules/*`
  (compute, network, lb-ingress, dns-tls, postgres, logsink, monitoring, alerting,
  backup, budget, project-services, bootstrap-state, secrets) are **historical only**.
  They are never `terraform apply`-ed and provision **no runtime resources**.
- No GCP project holds any Purp runtime resource. During decommission the `purp-deploy`
  deploy service account had **all** project IAM roles removed (including `roles/owner`)
  and was **deleted**; its local JSON key was shredded. Only the Google-created default
  compute SA remains (untouched).
- The empty `purp-tfstate-227258043873` state bucket could **not** be deleted
  programmatically: it retains a versioned copy of the empty state object, and deleting
  the `purp-deploy` SA (the only available credential) removed our ability to authenticate
  for the follow-up version+bucket delete. The bucket holds **no secrets** (verified:
  `resources=[]`, `outputs={}`). It must be deleted from the GCP console (see runbook).

The `terraform` job was **removed** from the active verification workflow
(`.github/workflows/plan6a-verify.yml`) in the integration-readiness increment:
the live architecture is Railway + Cloudflare + Privy, so linting dormant GCP
Terraform kept a permanently-red CI job (36 `tflint` style issues on modules that
provision nothing) for abandoned infrastructure. This `infra/` tree is retained
as **archived historical reference only** — never `terraform apply`/`import`/
`validate`-ed in CI, never a cloud mutation. If GCP is ever revived, restore the
job with per-module `required_version`/`required_providers` blocks and prune the
unused variables first.

## Re-introducing GCP

Only if a *specific technical requirement* proves Railway/Cloudflare/Privy cannot meet
it. That would be a fresh, separately reviewed decision — not a revival of this plan.
