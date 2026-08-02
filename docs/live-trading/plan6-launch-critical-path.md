# Live-Trading Launch — Maximum-Speed Critical-Path Program (4 gates)

> **LEAN EXECUTION MODE (see `plan6-lean-execution-mode.md`) supersedes this document's organizational/process gates.** Named-owner requirements, approvals, sign-offs, two-person approval, approval-of-record, stage pauses, and provider-comparison prerequisites are NON-BLOCKING. Only technical dependencies (access/credentials/official protocol facts/failing build-test-deploy-signature-safety) may block development.


Planning only. This schedule sequences the **fastest safe** path to a private mainnet
canary, staged public launch, real-money exposure, and (separately) performance-fee
collection. **Speed does not waive** security, external verification, reconciliation,
legal approval, or emergency controls. **No mainnet transaction and no fee collection
occur to meet a deadline.**

## The honest critical path (read first)

The critical path is **dominated by external verifications, human approvals, provider
onboarding, and cloud access — not by engineering.** Engineering can finish the
provisionable slice quickly, but it **cannot start the Gate-1 clock** until you provide
(today): cloud access + a tool-provisioned runner, the official RH-Lighter **testnet**
signing-domain + USDG contract facts, and a testnet signer credential (via an audited
out-of-band path). The "24-hour" label therefore applies only to the engineering slice
**after** those unblock; several external items have vendor/legal lead times engineering
cannot compress.

Environment reality (from Plan 6A.1): this workspace has **no cloud credentials** and
**no `terraform`/`docker`/`gcloud`** — so even the engineering provisioning requires a
tool-provisioned CI/runner + cloud access from you.

Owners are **role placeholders** (Ops / Security / Compliance / Legal / Product / Launch
authority). They are **BLOCKED_REQUIRED** until you name real humans; no owner or approval
is invented.

---

## Gate 1 — 24-hour testnet qualification

| # | Task | Owner | Prerequisite | External dependency | Earliest start | Est. duration (eng.) | Blocker | Required evidence | Gate |
|---|---|---|---|---|---|---|---|---|---|
| 1.1 | Finish 6A.1 design + review package (Groups 1–22) | Ops+Security | 6A.1 approved (done) | none | now | ~0.5–1 d | tools for TF checks | sanitized `terraform plan`, cost, security review | unlocks 6A.2 |
| 1.2 | Approve 6A.1 plan + resource inventory + cost + destructive actions | You (Launch/Ops) | 1.1 | none | after 1.1 | human | signed approval | unlocks 1.3 |
| 1.3 | Provision testnet-staging infra (managed **PostgreSQL 16**, IAM, secret *containers*, network) via `terraform apply` | Ops | 1.2 + **cloud access** | **GCP/Cloudflare/DB access** | after 1.2 | ~0.5–1 d | cloud creds | apply log, resource IDs, drift=0 | — |
| 1.4 | Backup/restore + PITR drill | Ops | 1.3 | managed DB | after 1.3 | ~0.25 d | — | drill log + RPO/RTO | — |
| 1.5 | Deploy API + worker + frontends to testnet-staging (enforced CSP) | Ops | 1.3 | Cloudflare/Railway | parallel w/ 1.4 | ~0.5 d | — | health + E2E + CSP report | — |
| 1.6 | **Signer custody: KMS compatibility proof + threat model** | Security | signer code (done) | **Lighter SDK access** | now (research) / after creds (proof) | proof ~0.5 d | SDK needs raw VSK → custody decision | signed compatibility report | gates 1.8 |
| 1.7 | Deploy isolated signer + emergency controller + independent gateway (private mTLS) | Ops+Security | 1.3, 1.6 | **GCP + testnet signer credential** | after 1.6 | ~0.5–1 d | signer credential (out-of-band) | deploy records, private-ingress proof | — |
| 1.8 | **Official signing-domain verification (RH Lighter testnet)** | Security | 1.7 | **RH Lighter (external)** | after 1.7 | external | elliot.ai vs RH-Chain discrepancy | signed-domain evidence | — |
| 1.9 | Real signer-backed **testnet** order + reconciliation | Ops+Security | 1.7, 1.8 | Lighter testnet | after 1.8 | ~0.5 d | — | order + recon evidence | — |
| 1.10 | Halt + emergency-exit drill (gateway with API/frontend/signer down) | Ops+Security | 1.7 | — | after 1.7 | ~0.5 d | — | drill records | — |
| 1.11 | **Official testnet USDG verification** (chain id, RPC, token, decimals, spender, deposit contract, bytecode/hash) | Security | — | **official source (external)** | now (research) | external | must be from official source; no mock/fork | verification report | — |
| 1.12 | External **testnet** deposit → Lighter settlement (where officially supported) | Ops | 1.11, 1.7 | chain + Lighter | after 1.11 | ~0.5 d | 1.11 hard stop if unsupported | full deposit evidence (SETTLED) | — |
| 1.G | **Gate 1 approval** | You | 1.1–1.12 | — | — | human | — | consolidated Gate-1 package | **unlocks Gate 2** |

**No mainnet transaction before Gate 1 is approved.**

---

## Gate 2 — private mainnet canary (after Gate 1 + mainnet external evidence)

| # | Task | Owner | Prerequisite | External dependency | Blocker | Required evidence | Gate |
|---|---|---|---|---|---|---|---|
| 2.1 | Official **mainnet** chain + contract registry (USDG) verification | Security | Gate 1 | **official source** | mainnet contract facts | verified mainnet registry entry | — |
| 2.2 | **Dedicated mainnet signer credential** (separate key/SA, HSM-backed per custody report) | Security | 1.6 | **out-of-band credential** | custody sign-off | key id + IAM + rotation/disable | — |
| 2.3 | Two-person approval configured; go/no-go authority matrix | You | Gate 1 | named owners | ownership | authority matrix | — |
| 2.4 | Canary controls: 1 internal operator agent, 1 market, **hard funded/notional/leverage/order-count/duration caps**, auto-halt thresholds, live operator monitoring | Ops+Security | 2.1–2.3 | — | caps approved | canary runbook w/ exact caps | — |
| 2.5 | Independently-tested emergency gateway + immediate credential-disable + withdrawal/recovery runbook | Security+Ops | Gate 1 drills | — | — | tested runbooks | — |
| 2.G | **Gate 2 approval + execution** (private only; no public users; no unrestricted agent creation) | You (two-person) | 2.1–2.5 | — | — | canary evidence + reconciliation | **unlocks Gate 3** |

---

## Gate 3 — staged public launch (after a successful, independently-reviewed canary)

| # | Task | Owner | Prerequisite | External dependency | Required evidence |
|---|---|---|---|---|---|
| 3.1 | Independent review of the canary | Security (external) | Gate 2 done | — | assessment report |
| 3.2 | Provider onboarding **live**: eligibility, wallet screening, email, push (fail-closed eligibility/screening) | Compliance+Ops | selection approved (§ providers) | **provider accounts** | per-provider live evidence |
| 3.3 | Legal/compliance: jurisdiction restrictions, eligibility rules, **published risk + autonomous-trading disclosures**, ToS, DPAs | Legal+Compliance | — | **legal turnaround** | signed approvals + published docs |
| 3.4 | Invite-only access; strict per-user funding caps; strict agent/exposure caps; limited markets; manual launch review; monitored onboarding; **immediate global disable** | Product+Ops | 3.1–3.3 | — | staged-launch controls |
| 3.G | **Gate 3 approval**; increase limits only after stable reconciliation + emergency drills + incident-free observation | You | 3.1–3.4 | — | observation record |

---

## Gate 4 — performance-fee collection (separate; never combined with first mainnet launch)

Until Gate 4 is **separately approved**, all obligations remain **`ACCRUED_UNPAID`** and the
frontend must not imply collection occurred. Before collecting any accrued fee, produce +
approve a separate architecture covering: collection rail; user authorization; high-water-mark
binding; exact obligation version; idempotency; reconciliation; partial failure; retries;
refunds; disputes; audit trail; legal disclosure; tax/accounting; **double-collection
prevention**. Owner: Product+Legal+Security. Prerequisite: proven mainnet execution +
reconciliation (post-Gate-3 stability). **Not on the launch critical path.**

---

## Parallelization

- **Parallel now (no cloud):** 1.1 (finish 6A.1 design), 1.6 (custody research/threat model),
  1.11 (official testnet USDG research), 3.3 legal drafting, provider candidate matrices.
- **Parallel after cloud access + 1.2 approval:** 1.3 (infra) ∥ 1.5 (deploy) ∥ 1.7 (signer/
  emergency) once 1.3 lands; 1.4 drill ∥ 1.5.
- **Serial (hard dependencies):** 1.7 → 1.8 (signing-domain) → 1.9 (order); 1.11 → 1.12
  (deposit); Gate 1 → Gate 2 → Gate 3 → Gate 4.

## Four separations

**A. Achievable within ~24h of engineering (once unblocked):** finish 6A.1 design/review
package; provision testnet-staging infra; deploy API/frontends/signer/controller/gateway;
backup/restore drill; halt/emergency drill; author all runbooks; run a signer-backed testnet
order **if** the signing domain + testnet credential are in hand.

**B. External dependencies engineering cannot accelerate:** RH-Lighter **signing-domain
verification**; official **testnet + mainnet USDG contract** facts (resolving the elliot.ai
vs RH-Chain discrepancy); **provider onboarding** (eligibility/screening/email/push);
**legal/compliance** approvals + disclosures; **cloud org/billing + credentials**; a
tool-provisioned runner.

**C. Required before a private mainnet canary (Gate 2):** Gate 1 approval; official mainnet
chain/registry; dedicated mainnet signer credential (HSM-backed per custody report);
two-person approval + authority matrix; caps; tested emergency gateway + credential-disable +
withdrawal/recovery runbooks.

**D. Required before public launch (Gate 3):** successful + independently-reviewed canary;
live provider integrations (fail-closed); legal/compliance approvals + published disclosures;
invite-only + jurisdiction + per-user caps + global-disable controls.

**E. Required before performance-fee collection (Gate 4):** the separate fee-collection
architecture approved; proven mainnet execution + reconciliation. Never combined with first
launch.

---

## What I need from you TODAY (to start the Gate-1 clock)

**Do NOT paste secret values into chat.** Secret *values* (signer keys, provider keys, DB
passwords, tokens) must be entered via an **audited out-of-band process into Secret Manager**;
give me only non-secret identifiers + confirmation they were provisioned.

**1. Named human owners (unblocks every gate):** Product, Qualified legal counsel, Compliance,
Security, Operations, Launch authority; and the **two-person** approver pair for mainnet.

**2. Approvals:** the Plan 6A.1 review package + Terraform plan + resource inventory + cost +
destructive-action inventory (unlocks 6A.2 provisioning).

**3. Cloud access + tooling:**
- GCP org/project **with billing**, plus: a one-time **bootstrap identity** for the Terraform
  **state bucket** (or you create it) and a **least-privilege Terraform service account** for
  apply; **read-only** identities for discovery. Approved **region** (or authority to select
  from the region-evidence recommendation).
- Cloudflare account + a **scoped API token** for Pages projects `purp-app`, `purp-win`.
- **Read-only** access (or an export) of the existing **Railway/Render** API + worker
  deployment so I can complete the deployment inventory (account/project/resource IDs,
  revision, commit, DB target, migration head).
- A **tool-provisioned CI/runner** with `terraform`, `tflint`, `trivy`, `checkov`, `conftest`,
  `infracost`, `docker` (this workspace lacks them).

**4. Official contract / venue information (external, blocking Gate 1):**
- RH-Lighter **testnet**: authoritative chain ID, RPC, **USDG** token address + decimals,
  spender, deposit contract, deployed **bytecode/code hash**, and the **official doc/provider
  confirmation** — and resolution of the **elliot.ai vs Robinhood-Chain signing-domain**
  discrepancy from an official source.
- The **signing-domain registration** path/turnaround for RH-Lighter testnet.
- A **testnet signer credential** (Lighter API key + subaccount) provisioned out-of-band.

**5. For Gate 2 (provide when Gate 1 nears approval):** official **mainnet** chain/RPC/USDG
registry facts; a **dedicated mainnet signer credential** (HSM-backed); confirmation of the
two-person approval + caps.

**6. Providers (after selection approval):** authorization to onboard the chosen eligibility /
wallet-screening / email / push providers and **sandbox** credentials per environment (I will
not create accounts or accept contracts speculatively).

## Standing guarantees

No mainnet transaction, no unrestricted activation, and no performance-fee collection occurs
to meet any deadline. Every gate remains blocked on real external evidence + the named human
approvals above. All Plan 3/4/5 external gates remain `BLOCKED_REQUIRED` until externally
verified.
