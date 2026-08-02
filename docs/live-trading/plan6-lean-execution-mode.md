# Plan 6 — Lean Execution Mode (authoritative)

This document **supersedes** every organizational/process gate in all other Plan 6
documents. Where any other Plan 6 doc says "BLOCKED_REQUIRED: named owner", "approval",
"sign-off", "two-person approval", "approval-of-record", "stage pause", "provider
comparison", "risk-acceptance signature", or similar, treat it as **non-blocking
documentation** — it must never pause implementation.

## Only these categories may block development

1. Missing repository or environment access.
2. Missing cloud account, billing, project, or deployment access.
3. Missing API key, credential, token, certificate, wallet, or signer key for a real integration.
4. Missing database, RPC, network, domain, DNS, or hosting resource required to run the system.
5. Missing **official protocol facts** that cannot safely be inferred: chain ID, RPC,
   signing domain, signature format, token address, token decimals, spender, deposit
   contract, account/subaccount behavior, required SDK version.
6. A failing build, test, migration, deployment, signature, transaction, reconciliation, or
   emergency operation.
7. A technical vulnerability that directly permits credential theft, unauthorized signing,
   unauthorized withdrawals/transfers, cross-user access, duplicate execution, incorrect
   balances, unreconciled exposure, or inability to halt/exit.

Everything else is **non-blocking**.

## Removed as development gates (void)

Named Product/Security/Operations/Legal/Compliance/Launch owners; two-person mainnet
approval; human-owner matrices; approval signatures; approval-of-record commits;
legal-review and compliance-review gates; provider comparison / three-vendor / formal
provider-selection approval; risk-acceptance signatures; formal owner sign-offs; cost
approval; destructive-action approval documents; separate documentation-only approval
commits; mandatory review packages before the next task; mandatory branch-per-stage;
mandatory unsquashed history; mandatory Terraform-plan approval before infra work; mandatory
Infracost; mandatory authenticated read-only discovery before provisioning; mandatory
import-vs-recreate reports; exhaustive inventory/environment/provider/SLO/legal matrices;
formal Plan 7 launch-readiness package; PostCSS/Next risk-acceptance signature; resolving
every low/informational scanner finding; scanner-zero-findings; waiting for external
legal/organizational review.

## Stage-pause removal

No stop after 6A.1 / 6A.2 / 6B / 6C / 6D. Continue automatically through infrastructure,
deployment, signer integration, testnet verification, mainnet preparation, and frontend
completion unless a category-1–7 technical dependency is hit.

## Infrastructure execution

When credentials exist, proceed: create state infra, `plan`, `apply`, provision DBs, SAs,
IAM, Secret Manager containers, networking, DNS, deploy services/frontends, monitoring,
backups, testnet + mainnet-disabled production infra — **no separate approval doc per
action**. Before any destructive action: back up where applicable, display the action,
preserve rollback, don't destroy stateful production. That operational check is sufficient.

## Mainnet technical safeguards (remain mandatory — engineering, not governance)

Dedicated mainnet credential; mainnet/testnet separation; verified chain ID, signing
domain, contract addresses, calldata; smallest initial funded amount; hard notional cap;
leverage cap; market allowlist; order-count cap; runtime cap; automatic halt; manual
emergency halt; reconciliation; credential-disable; withdrawal/recovery path; no arbitrary
signer transfer method; no frontend override of backend readiness. **The system enforces the
initial mainnet caps in code — no two-person approval required.**

## Testing kept (protects real functionality)

build/migrations/API-start/frontend-start pass; auth + ownership isolation; signer produces
a valid venue signature; idempotency; replay rejected; fencing; UNKNOWN reconcile;
balance/exposure reconcile; funding settles; emergency halt; cancellation; credential
disable; arbitrary transfer/withdrawal impossible. **Not** blocked by unrelated historical
tests, unavailable optional scanners/cost tools, incomplete doc tests, or browser matrices.

## Dependency vulnerabilities

The Next/PostCSS advisories are **technical debt**, not a blocker: both frontends are static
exports (no Next server runtime), build inputs are first-party, generated assets are scanned,
no secrets during build. A separate Next-16 migration task is tracked and does not block
infra/signer/testnet/trading work.

## Blocker reporting format (only)

| Blocker | Exact missing technical input | Why implementation cannot continue | Smallest action to unblock |
|---|---|---|---|

No approver/owner/legal/compliance/risk-signature/doc-approval/cost/stage rows.

## Return only when

(1) a real technical credential/API key is required; (2) an official protocol fact is
unavailable; (3) a build/deploy/signature/transaction/safety mechanism fails; (4) live
testnet trading is operating; (5) live mainnet trading is operating.
