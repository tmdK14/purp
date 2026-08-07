# Cost model — `testnet-staging` (Plan 6A.1, DESIGN ONLY)

Proposed monthly cost estimate for the `infra/envs/testnet-staging` composition.
Figures are **planning estimates**, not quotes — `infracost breakdown --path .` in CI
produces the authoritative number, which must be diffed against this document
(>20% drift requires an update). All amounts USD/month. Region is **unselected**
(BLOCKED_REQUIRED); estimates assume a mid-cost US region (e.g. `us-central1`) and
`compute_platform = cloud_run` (the candidate default, **not** the final choice).

## Assumptions

- Testnet only; low traffic (single-digit RPS peak), no HA on PostgreSQL.
- Signer/gateway are always-on (min_instances = 1, **no scale-to-zero**) because
  they run background loops — this is the dominant idle cost.
- CMEK disabled by default (`enable_cmek = false`); adds ~$0.06/key/month + per-use
  when enabled.
- Egress modest; one reserved static NAT IP for venue allowlisting.
- Prices rounded; sustained-use discounts not modeled.

## Per-resource estimate

| Module / resource                         | Qty | Unit basis                      | Low | Expected | High |
|-------------------------------------------|-----|---------------------------------|-----|----------|------|
| postgres — Cloud SQL PG16 db-custom-2-7680 (zonal) | 1 | 2 vCPU / 7.5 GB, always-on | 95  | 130      | 170  |
| postgres — 20 GB PD_SSD + autoresize      | 1   | storage                         | 3   | 5        | 10   |
| postgres — PITR/backup retention          | 1   | backup storage                  | 3   | 6        | 12   |
| compute — signer (Cloud Run min=1, CPU always on) | 1 | 1 vCPU/512Mi always allocated | 15  | 30       | 45   |
| compute — gateway (Cloud Run min=1)       | 1   | 1 vCPU/512Mi always allocated   | 15  | 30       | 45   |
| network — serverless VPC connector (min 2)| 1   | 2x e2-micro equiv               | 10  | 18       | 26   |
| network — Cloud NAT + 1 static IP         | 1   | gateway hours + IP + data       | 5   | 9        | 15   |
| network — VPC flow logs (50% sampling)    | 1   | log volume                      | 1   | 4        | 10   |
| lb-ingress — 2 internal regional LBs      | 2   | forwarding rule + proxy hours   | 20  | 36       | 50   |
| kms — 4 software keys                     | 4   | $0.06/key + ops                 | 1   | 1        | 3    |
| secrets — 6 secret containers             | 6   | $0.06/active secret + access    | 1   | 2        | 4    |
| dns-tls — 1 managed zone + certs          | 1   | zone + cert mgr                 | 1   | 2        | 4    |
| logsink — audit log bucket (400d, locked) | 1   | retained log volume             | 2   | 6        | 15   |
| monitoring — uptime checks + SLOs         | 1   | first checks mostly free        | 0   | 2        | 5    |
| alerting — channels + policies            | 1   | free tier typically             | 0   | 0        | 1    |
| backup — vault + SQL export bucket        | 1   | backup + GCS storage            | 3   | 6        | 12   |
| cloudflare — 2 Pages projects             | 2   | Pages free/Pro                  | 0   | 0        | 20   |
| **Total (env)**                           |     |                                 | **178** | **~293** | **~461** |

**Planning midpoint ≈ $290/month.** The `budget` module default `monthly_amount`
is set to **$300** to bracket the expected case.

## Budget-alert thresholds (module `budget`)

- **50%** ($150) — informational.
- **80%** ($240) — warning to ops channel.
- **90%** ($270) — escalation.
- **100%** ($300, current spend) — page.
- **100% forecasted** — early page before month-end overrun.

## Idle-cost resources (spend even at zero traffic)

These accrue cost regardless of usage and dominate a low-traffic testnet bill:
1. Cloud SQL instance (always-on) — largest line item.
2. Signer + gateway Cloud Run min_instances = 1 with CPU always allocated
   (required for background loops; scale-to-zero is deliberately disabled).
3. Serverless VPC connector minimum instances.
4. Two internal load balancers (forwarding-rule + proxy hours).
5. Reserved static NAT IP + NAT gateway hours.
6. Locked audit-log bucket retention (grows monotonically for 400 days).

Cost-reduction levers (deferred, human decision): choose a cheaper region;
consolidate signer+gateway ingress if the shared-failure-domain review allows
(it currently does **not** — independence is required); reduce connector minimum;
shorten log retention if compliance allows.

## Quota needs (request before 6A.2 apply)

- Cloud SQL instances: +1 (PG16).
- Static external IP addresses: +1 (NAT egress).
- VPC networks / subnetworks: +1 / +3.
- Serverless VPC access connectors: +1.
- Regional internal managed LB forwarding rules: +2.
- Cloud KMS keys: +4. Secret Manager secrets: +6.
- If `compute_platform = gke`: node quota (vCPU) for the pool.
- If `compute_platform = confidential_vm`: N2D (SEV-capable) vCPU quota.

## Enumerated DESTRUCTIVE / CREATIVE Terraform actions (approval-before-creation gate)

Every item below is a `terraform apply`-time create/modify/destroy that is
**gated**: it must not run in 6A.1 and requires a named human owner's approval at
the 6A.2 gate (per the execution manifest human-decision boundaries). `create` of
a billable or durable resource is treated as gated just like `destroy`.

**A. Bootstrap (must precede backend switch):**
1. Create GCS state bucket (`bootstrap-state`) — durable, `prevent_destroy`.
2. Create state access-log bucket — durable, `prevent_destroy`.

**B. Foundational (per env):**
3. Enable project service APIs (`project-services`).
4. Create VPC, 2 subnets, VPC connector, router, NAT, static IP, PSA range +
   peering, firewall rules (`network`).
5. Create 4 service accounts + IAM bindings + workload-identity bindings (`iam`).

**C. Custody / secrets (custody-critical):**
6. Create KMS keyring + 4 crypto keys — durable, `prevent_destroy`; **destroying a
   key is irreversible data loss** (highest-severity gate).
7. Create 6 Secret Manager **containers** (no values) (`secrets`).

**D. Data (stateful):**
8. Create Cloud SQL PG16 instance — durable, `prevent_destroy` +
   `deletion_protection`; **destroy is catastrophic**.
9. Create logical database(s).

**E. Compute + ingress:**
10. Create signer service (private) + gateway service (independent origin).
11. Create 2 internal LBs (health checks, backend services, URL maps, HTTPS
    proxies, forwarding rules).

**F. Edge / DNS:**
12. Create managed DNS zone + records + managed TLS certs + mTLS trust config.
13. Create 2 Cloudflare Pages projects + custom-domain records.

**G. Observability + protection:**
14. Create log sink + locked audit-log bucket — durable, `prevent_destroy`.
15. Create backup vault + SQL export bucket — durable, `prevent_destroy`.
16. Create monitoring uptime checks, SLOs, dashboard, alert channels, policies.
17. Create billing budget + threshold alerts.

**H. Explicitly OUT OF SCOPE for 6A (Plan 7, human decision):**
- Any resource gated behind `mainnet_enabled` in `prod-mainnet-disabled`
  (mainnet PostgreSQL, mainnet signer). These stay `count = 0`.
- Any `terraform destroy` of a `prevent_destroy` resource — blocked by lifecycle;
  a real teardown requires removing the guard in a separately reviewed change.

**Gate mechanics:** a saved plan is bound to
`{git_commit, terraform_lock_hash, tfvars_hash, module_source_hashes}`; a stale
plan is never eligible for apply. No item A–G is applied until the plan +
inventory are approved by a named human owner at the 6A.2 gate (Group 23).
