# Plan 6A.1 — IAM & Service-Account Matrix

**Status: DESIGN ONLY (§9).** Authored least-privilege IAM design to be codified in
the Terraform `iam` module (`source = "../../modules/iam"`, per the execution
manifest) — **authored, not applied**. No service account, role binding, or IAM
policy is created here. No cloud call is made.

Grounding: `plan6a1-execution-manifest.md` (iam module: deny `roles/owner`),
`plan3-gcp-deployment.md` §2/§3/§4 (per-service least-privilege SAs, KMS decrypt
scoping, DB roles), `services/*/app/entrypoint.py` (deployables).

## Binding rules

1. **One service account per deployable.** No shared SA across deployables.
2. **Least privilege.** Each SA gets only the specific predefined/custom roles it
   needs, scoped to specific resources.
3. **Workload Identity.** Runtime SAs authenticate via workload identity — no
   long-lived downloaded SA keys where the platform supports it.
4. **Deny by default.** No binding is granted that is not explicitly required.
5. **NO `roles/owner`, NO `roles/editor`, NO wildcard (`*`) roles or members.**
   (The `iam` module denies `roles/owner`; this matrix extends the ban to
   `roles/editor` and any wildcard.)
6. **Per-environment separation.** Distinct SAs + bindings + KMS keys + secrets
   per environment (local / test / testnet-staging / prod-mainnet-disabled).
7. **Human roles are placeholders (`BLOCKED_REQUIRED`)** — no named human is
   invented; no human role holds KMS decrypt (§2 of plan3: "No human role has
   decrypt").

## Service accounts (one per deployable)

| SA (logical) | Deployable | Auth model | May do | May NOT do |
|---|---|---|---|---|
| `sa-api` | Consumer API (`apps/api`) | Workload identity | DB (app role, DML), read its own secrets, request bounded signer action, call providers/chain RPC, write logs/metrics | Sign arbitrary payloads; read signer KMS keys; DDL; read other SAs' secrets |
| `sa-worker` | API worker (`start_worker.py`) | Workload identity | DB (app role, DML), read its own secrets, write logs/metrics | Public ingress; KMS decrypt; DDL |
| `sa-signer` | Signer (`services/signer`) | Workload identity | KMS **decrypt/encrypt on its env KEK only**; signer DB role (append-only own tables); egress → {KMS, Lighter} | Read user/order/fee tables; public ingress; read app secrets; use another env's key |
| `sa-controller` | Emergency controller | Workload identity | mTLS → signer; Lighter reads; emergency DB role (own tables); write logs | Hold any key; KMS decrypt; DDL; read user/order/fee tables |
| `sa-gateway` | Emergency gateway | Workload identity | mTLS → controller; read gateway token secret only | Hold venue key; KMS decrypt; DB write beyond via-controller; read app/signer secrets |
| `sa-terraform` | Terraform CI runner | Workload identity (CI OIDC) | Author/plan (`-backend=false` in 6A.1); in 6A.2, apply approved plan | `owner`/`editor`; delete state bucket; act outside the approved plan; run in 6A.1 apply |
| `sa-readonly-ops` | Read-only operations | Workload identity | Read-only: logs, metrics, monitoring, resource metadata | Any mutation; secret **value** access; KMS use; DB write |

> No SA above is granted `roles/owner`, `roles/editor`, or any `*` wildcard role.
> `sa-terraform` receives the **specific** admin roles for the resource types in
> the approved inventory (e.g. `roles/iam.serviceAccountAdmin`,
> `roles/cloudsql.admin`, `roles/cloudkms.admin` for keyring lifecycle) — each
> enumerated and reviewed, never `owner`. Whether `sa-terraform` holds these at
> all in 6A.1 is moot: 6A.1 is plan-only (`-backend=false`, no apply).

## KMS binding (custody metadata only — no VSK/DEK/KEK material)

| Key (per env) | Who may `cryptoKeyVersions.useToEncrypt/Decrypt` | Who may admin |
|---|---|---|
| `purp-signer-testnet/kek` | `sa-signer` (testnet) **only**, via IAM condition binding op to the signer identity | `sa-terraform` (keyring lifecycle only; NOT decrypt) |
| `purp-signer-mainnet/kek` | `sa-signer` (mainnet) **only** — future; disabled in 6A/6B until approved | `sa-terraform` (lifecycle only) |

- The KEK **never leaves KMS**; no human role and no other SA has decrypt.
- `sa-terraform` may create/rotate the keyring/key but has **no crypto-use** role.
- HSM protection level where economically appropriate (plan3 §2).

## Secret Manager read scoping (which SA may read which secret)

Deny-by-default: an SA can read **only** the secrets listed for it. The `secrets`
module holds **metadata only — no secret values, no data-bearing versions**
(execution manifest).

| Secret (per env) | Readable by |
|---|---|
| `DATABASE_URL` / app DB creds | `sa-api`, `sa-worker` |
| Migration DB creds | `sa-terraform` (migration job) only |
| Signer DB role creds | `sa-signer` only |
| Emergency-controller DB role creds | `sa-controller` only |
| Provider API keys (eligibility/screening/email/push) | `sa-api` only (per-environment keys) |
| Chain RPC key | `sa-api` only |
| `PURP_EMERGENCY_GATEWAY_TOKEN` | `sa-gateway` (and `sa-controller` for verification) only |
| Metrics token | `sa-api` (serve) + monitoring scrape identity (read) |
| Admin token | `sa-api` only |

- No SA reads a secret outside its row. `sa-signer` cannot read app/provider
  secrets; `sa-api` cannot read signer DB or gateway token; `sa-readonly-ops`
  reads **no** secret values (metadata/resource state only).
- Cross-environment reads are impossible (separate projects/secrets per env).

## Deny-by-default posture summary

- Default = no access. Every binding above is an explicit allow.
- No `roles/owner`, `roles/editor`, or wildcard members/roles anywhere.
- Human decrypt = **none**. Human admin roles = `BLOCKED_REQUIRED` placeholders
  (Ops / Security owners), granted only by named-human approval outside 6A.1.
- Break-glass access (if any) is a separately reviewed, audited, time-bound path —
  not a standing binding — and is a **BLOCKED_REQUIRED** decision.

## Not authorized here

No SA, role binding, IAM policy, KMS key, or secret is created. This matrix is an
input to the Terraform `iam`/`kms`/`secrets` modules (authored, no apply) and to
the 6A.1 review package.
