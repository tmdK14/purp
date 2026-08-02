# Gate-1 Access Handoff (actionable checklist)

For a human to action directly. **Never paste secret values into chat or into Git.** Secret
*values* are entered through the audited out-of-band mechanism (see the last section) once
Secret Manager exists; provide only non-secret identifiers + confirmation.

Legend: **RO** = read-only, **RW** = write. Owner column is a role placeholder
(BLOCKED_REQUIRED until named). "Validation" = a command/check that confirms the access
works without performing a write.

---

## A. Needed NOW for read-only discovery (no writes)

| # | System | Exact account/project/resource | Role/permission | RO/RW | Why | When | Secrets? | Safe delivery | Validation | STOP condition | Owner |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A1 | **Railway** | org + project hosting `purp-api` (Dockerfile) + worker (`railway.worker.toml`) | Viewer / read-only | RO | Deployment inventory: deployment ID, revision, commit, env vars (names), DB target, migration head | now | no (identifiers only) | invite my read-only account / share project IDs + latest deployment metadata | `railway status` (RO) or dashboard export | any RW scope offered → decline, request RO | Ops |
| A2 | **Cloudflare** | account + Pages projects `purp-app`, `purp-win` | Pages: Read | RO | Confirm current deployment, custom domains, headers; inventory | now | no | invite RO member / share account + project IDs | `wrangler pages project list` (RO) | token with broad scope → request Pages:Read only | Ops |
| A3 | **Render** (if still used) | blueprint from `render.yaml` (`purp-api`, sqlite/demo) | Viewer | RO | Confirm whether Render is live/decommissioned | now | no | share service ID / status | dashboard status | — | Ops |
| A4 | **GCP** | org + any existing project(s) | `roles/viewer` (org or project) | RO | Confirm existing resources (should be none for live-trading); baseline for IaC | now | no | grant Viewer to a discovery identity | `gcloud projects list` / `asset inventory` (RO) | Editor/Owner offered → request Viewer | Ops/Security |
| A5 | **Existing DB metadata** | the DB behind `DATABASE_URL` used by prod API | connection metadata only (version, host region, migration head) | RO | Confirm `alembic current`, PG version, size for the host comparison | now | **URL contains a password → do NOT share the URL**; share only version/region/head | out-of-band summary (no DSN) | `SELECT version();` + `alembic current` run by the DB owner, results shared | DSN pasted anywhere → treat as secret leak | Ops |
| A6 | **Deployment revision/commit metadata** | Railway + Cloudflare current builds | build metadata | RO | Pin the running commit per deployable (public 200 ≠ revision) | now | no | dashboard/build logs export | compare to `git rev-parse` | — | Ops |
| A7 | **DNS provider** | zones for the API, app, web, and future gateway origins | Read | RO | Trust-boundary + independent-gateway-origin design | now | no | share zone list / RO access | `dig`/console | — | Ops |

---

## B. Needed AFTER 6A.1 approval for provisioning (6A.2 — write, gated)

Do not grant these until the 6A.1 review package + Terraform plan are approved.

| # | System | Exact resource | Role/permission | RO/RW | Why | When | Secrets? | Safe delivery | Validation | STOP condition | Owner |
|---|---|---|---|---|---|---|---|---|---|---|---|
| B1 | **GCP billing** | an approved billing account | Billing Account User (linked to testnet project) | RW (billing link) | Managed PG + KMS + compute incur cost | after 6A.1 approval | no | link billing to the approved project | `gcloud billing projects describe` | no budget/alerts set → set first | Ops/Launch |
| B2 | **Approved testnet project IDs** | e.g. `purp-testnet-staging` (+ separate future-mainnet project, not created in 6A) | — | — | Environment isolation (separate projects per env) | after approval | no | you provide/confirm the project IDs | `gcloud projects describe` | testnet + mainnet sharing a project → reject | Ops/Security |
| B3 | **Terraform state bootstrap** | one-time GCS state bucket (versioned, UBLA, public-access-prevention, CMEK, retention, audit logs) | a scoped bootstrap identity OR you create the bucket | RW (one-time) | The state backend chicken-and-egg (own reviewable plan, not an init script) | after approval | no | you create per the `bootstrap-state` module, or grant a time-boxed bootstrap SA | bucket exists + versioning on | bucket public or unversioned → stop | Ops/Security |
| B4 | **Terraform service account** | least-privilege TF apply SA (no `roles/owner`) | scoped roles per `infra/modules/iam` | RW (apply) | Run the approved `terraform apply` | after approval | key: **no** (use workload identity, no exported key) | workload-identity federation; no JSON key in Git | `terraform plan` clean under the SA | exported SA key requested → refuse, use WIF | Security |
| B5 | **PostgreSQL provisioning approval** | managed PG 16 (approved host from the comparison) | — | — | Create the testnet DB | after host approval | no | approve host + region | instance up + `alembic upgrade head` | host chosen from a config file, not evidence → stop | Ops |
| B6 | **IAM + Secret Manager metadata approval** | SAs, bindings, secret *containers* | — | — | Create identities + empty secret containers | after approval | no (containers only) | approve the IAM matrix | `gcloud secrets list` (empty) | any secret VALUE in the plan → stop | Security |
| B7 | **Cloudflare deployment token** | scoped token for Pages `purp-app`, `purp-win` | Pages: Edit (those projects only) | RW | Deploy frontends to testnet-staging | after approval | **yes (token)** | out-of-band → Secret Manager, not chat | test deploy to a preview | account-wide token → request project-scoped | Ops/Security |
| B8 | **Railway deployment credentials** | project deploy token | deploy scope | RW | Deploy API + worker to testnet-staging | after approval | **yes (token)** | out-of-band → Secret Manager | staging deploy health 200 | broad token → scope down | Ops/Security |
| B9 | **DNS-change approval** | records for the API/app/web/gateway origins | — | RW (specific records) | Point staging + independent gateway origin | after approval | no | approve exact records | `dig` resolves | wildcard/broad change → restrict | Ops |

---

## C. Needed for Gate-1 external verification (external, blocking)

| # | Item | Exact detail required | RO/RW | Why | When | Secrets? | Safe delivery | Validation | STOP condition | Owner |
|---|---|---|---|---|---|---|---|---|---|---|
| C1 | **RH-Lighter testnet chain ID** | authoritative integer chain ID | — | Funding + signing correctness | before any tx | no | official doc/provider confirmation | matches official source | inferred/fixture value → STOP, keep `CONTRACT_REGISTRY_UNVERIFIED` | Security |
| C2 | **Testnet RPC** | authoritative RPC URL | — | chain reads/inclusion | before deposit | maybe (keyed RPC) | out-of-band if keyed | `eth_chainId` == C1 | unofficial RPC → STOP | Security |
| C3 | **Signing domain** | the exact signing domain for RH-Lighter testnet | — | protected orders | before order | no | official confirmation | venue accepts a signed test | elliot.ai assumed valid without confirmation → STOP | Security |
| C4 | **Signing-domain registration procedure** | how to register/verify the domain | — | unblock signing gate | before order | no | official procedure | gate flips only on real verification | — | Security |
| C5 | **Testnet account + subaccount behavior** | API-account/subaccount model + limits | — | per-agent isolation | before order | no | official docs | matches SDK behavior | — | Security |
| C6 | **Testnet signer credential** | Lighter API key + subaccount index (the SDK needs a raw key) | — | signer-backed order | before order | **yes (VSK/API key)** | out-of-band → Secret Manager (never chat/Git) | signer produces a venue-accepted signature | key sent in chat → treat as compromised, rotate | Security |
| C7 | **Official USDG address** | token contract address | — | funding | before deposit | no | official source | on-chain code matches | doc-only/manual copy → verify bytecode first | Security |
| C8 | **Decimals** | USDG token decimals | — | amount correctness | before deposit | no | official source / on-chain | `decimals()` on-chain | mismatch → STOP | Security |
| C9 | **Spender** | approve() spender address | — | allowance | before deposit | no | official source | matches deposit flow | — | Security |
| C10 | **Deposit contract** | destination deposit contract | — | deposit | before deposit | no | official source | on-chain code matches | — | Security |
| C11 | **Deployed bytecode / code hash** | code hash of USDG + deposit contract | — | registry verification (no doc-only registration) | before registration | no | on-chain | matches official reference | mismatch → STOP | Security |
| C12 | **Official confirmation source** | doc URL / provider ticket confirming C1–C11 | — | audit trail | before registration | no | link/ticket | recorded with timestamp + verifier | — | Security |
| C13 | **External testnet wallet for the deposit** | a designated externally-controlled wallet | — | real external deposit | before deposit | **private key: no — the wallet signs its own deposit externally** | you designate the address; it signs externally | address funded on testnet | app asked to hold the wallet key → refuse (browser never builds calldata) | Ops |

---

## Out-of-band secret-entry procedure (once Secret Manager exists)

1. Provisioner authenticates to the approved GCP project with the least-privilege
   secret-admin role (not Owner).
2. For each secret **container** (created by Terraform metadata, empty): add a version via
   `gcloud secrets versions add <name> --data-file=-` reading from a local file that is
   **shredded** afterwards — never from shell history (prefix the command with a space where
   the shell is configured to skip history, and use `--data-file`, not inline `--data`).
3. Grant only the specific runtime SA `roles/secretmanager.secretAccessor` on that secret.
4. Record in the env registry: secret name, consumer SA, rotation owner, last-rotated — **no
   value**.
5. CI masks the variable; the value never appears in logs, plan artifacts, state, or Git.

**STOP:** if any secret value is ever pasted into chat, a PR, Terraform variables committed
to Git, Terraform state, a plan artifact, a CI log, shell history, or documentation — treat
it as compromised, rotate immediately, and record the incident.
