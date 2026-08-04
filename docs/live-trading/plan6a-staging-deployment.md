# Plan 6A — fail-closed live-testnet staging deployment (runbook + state)

Source SHA (required): `0331efecad478003795f100cc23ab3f7e08a0cf9`
Branch: `live-trading/plan-6a` · Railway account: Tahmid (tahmidchy863@gmail.com)
Project: `purp-staging` (`88480e72-7a1a-408f-af82-fc652fe14691`)
Environment: `staging` (`e7450437-a411-43ee-8760-9b413b145061`)

> **Status of this increment:** DEPLOYED. After the operator created + verified a
> manual `Postgres16-plan6a` backup (`2026-08-05 03:34`, 4.28 GB, Completed,
> Locked) and authorized the deploy, all three backend services were rebuilt from
> the current remote head and are Online. The boot migration reached head
> `agentdeploylive01` on the live staging DB. See "§8 DEPLOYMENT EXECUTED".
> Submission stays disabled; no key registration / approval / deposit / order /
> frontend deploy was performed. Frontend deployment remains deferred to Codex.

---

## 1. Deployment checkpoint (verified read-only)

| Item | Value |
|---|---|
| Local SHA | `0331efecad478003795f100cc23ab3f7e08a0cf9` |
| Remote SHA (`origin/live-trading/plan-6a`) | identical |
| Clean tree | yes (only untracked `docs/live-trading/plan6a-session-log.md`) |
| CI at HEAD | `plan6a-verify` ✅, `v1-vault-mode-pg16-matrix` ✅, `agent-deployment-mode-pg16-matrix` ✅ |
| Alembic head (repo) | single head `agentdeploylive01` |
| Railway CLI auth | logged in (Tahmid) |

### Target services (staging)

| Service | Service ID | Current deployment (rollback target) | State |
|---|---|---|---|
| `purp-api-plan6a` | `21d30013-c03c-4cbf-8193-2cfdfae2433d` | `23212d4e-9638-43f0-b3dd-835540da1cdc` | SUCCESS (2026-08-03) |
| `purp-worker-plan6a` | `6700f66b-4503-412b-b0c5-9261add377d0` | `1caecc73-e867-49a9-8599-fef9f51136c5` | SUCCESS (2026-08-03) |
| `purp-lighter-signer` | `cf3aaa63-4d48-4f23-b254-18d9f38ac774` | `1a75491a-e784-467f-b7b5-423a388af059` | Online (2026-08-03) |
| `Postgres16-plan6a` | `5fbcdceb-1325-4c7c-8f9c-1b0fb065289e` | — | `postgres-ssl:16.14` |
| `Redis-plan6a-v2` | `5895536d-850e-499e-aa4f-1972f0a71aac` | — | `redis:8.2.1` |

All three backend services are already deployed and running from an **earlier**
SHA (2026-08-03); this increment targets a redeploy from `0331efe`.

### Frontend (intentionally deferred to Codex)
- `purp-app` deployment `e8dc9f2d-33d3-4b90-b659-39cf67cd9fc6` (SUCCESS, 2026-08-03).
- `purp-app-ui-preview` `e049eddf-...` (SUCCESS, 2026-07-29), `purp-app-privy-preview`
  `5fdc267f-...` (SUCCESS, 2026-07-30) — Codex's UI-preview surfaces.
- **No frontend is deployed by this increment.** Codex owns `ui/frontend-polish`
  (not on origin). The definitive frontend build belongs to that branch; the
  current frontend deployment is left unchanged.

---

## 2. Why the deploy is operator-gated (not auto-executed here)

1. **Mandatory pre-migration backup is not available via the Railway CLI.**
   `railway --help` has no `backup` command; on-demand Postgres snapshots are a
   dashboard/API operation. Section 5 requires a verified backup **before** the
   API's boot-time migrations run, so the API migration step cannot be gated
   correctly from the CLI.
2. **A config blocker must be fixed first.** `purp-api-plan6a` and
   `purp-worker-plan6a` still carry `PURP_PAPER_TRADING_ENABLED` set truthy. The
   `0331efe` code fail-closes on that: `app/config.reject_enabled_simulation_env()`
   (called during `Settings()` construction, config.py:590) raises
   `SimulationModeRejected` for any enabled deprecated paper flag
   (`PURP_PAPER_TRADING_ENABLED`, `PURP_SHADOW_MODE_ENABLED`,
   `PURP_PAPER_DEPOSITS_ENABLED`, `PURP_PAPER_WITHDRAWALS_ENABLED`,
   `PURP_V1_PAPER_INITIAL_BALANCE`, `PURP_ALLOW_MOCK_FALLBACK`). **Deploying
   `0331efe` before disabling that flag would crash-loop on boot** — the
   fail-closed guard working as designed.
3. **Live shared environment.** A bare `railway domain` (intended as a read)
   unintentionally created a public domain on the fail-closed signer during this
   session; it was immediately deleted (`railway domain delete ... --service
   purp-lighter-signer`). This concretely shows autonomous Railway mutations
   against a live shared project (Codex's UI previews + the online signer + a
   shared Postgres) carry collateral risk. Deploys/migrations are left to an
   operator with hands-on control.

---

## 3. Fail-closed config audit (values never printed)

Asserted by fetching each flag and printing only PASS/FAIL:

| Service | Flag | Result |
|---|---|---|
| signer | `PURP_LIGHTER_SUBMISSION_ENABLED` | fail-closed ✓ (false/absent) |
| signer | `PURP_LIGHTER_VENUE_FACTS_VERIFIED` | fail-closed ✓ (false/absent) |
| api | `PURP_EXECUTION_ENABLED` | fail-closed ✓ |
| api | `PURP_AGENT_LIVE_TRADING_ENABLED` | fail-closed ✓ |
| api | `PURP_PUBLIC_LIVE_ENABLED` | fail-closed ✓ |
| api | `PURP_RESTRICTED_LIVE_ENABLED` | fail-closed ✓ |
| api | `PURP_AGENT_WORKER_ENABLED` | fail-closed ✓ (worker loop off on the API) |
| api | `PURP_PAPER_DEPOSITS_ENABLED` / `PURP_PAPER_WITHDRAWALS_ENABLED` | fail-closed ✓ |
| **api / worker** | **`PURP_PAPER_TRADING_ENABLED`** | **⚠ ENABLED — must be disabled/removed before deploy (see §2.2)** |
| worker | `PURP_EXECUTION_ENABLED`, `PURP_AGENT_LIVE_TRADING_ENABLED` | fail-closed ✓ |
| worker | `PURP_AGENT_WORKER_ENABLED` | enabled (expected — this is the worker) |

- No credential material (`*OWNER*`, `*ACCOUNT_INDEX*`, `*API_KEY_INDEX*`,
  `*PRIVATE_KEY*`, `*LIGHTER_API*`) is present in the API or worker environment.
- API-key private material lives only in the signer (`PURP_SIGNER_INTERNAL_TOKEN`
  is the internal auth token, not the venue key; the venue key is provisioned
  only into the signer and is absent here).
- Testnet fencing: venue chain id `46630` and signing-domain `300` are code
  constants (`app/venues/lighter/endpoint_profile.py`, `check_live_testnet_readiness.py`),
  not operator env; `RPC_URL` present.

Required variable NAMES observed (no values): signer —
`PURP_LIGHTER_SUBMISSION_ENABLED`, `PURP_LIGHTER_VENUE_FACTS_VERIFIED`,
`PURP_SIGNER_INTERNAL_TOKEN`, `PURP_SIGNER_SERVICE_ID`, `RAILWAY_PRIVATE_DOMAIN`;
api/worker — `PURP_ENVIRONMENT`, `PURP_DATABASE_URL`, `PURP_RUNTIME_REDIS_URL`,
`PURP_SIGNER_URL`, `PURP_SIGNER_INTERNAL_TOKEN`, `PURP_EXECUTION_ENABLED`,
`PURP_AGENT_LIVE_TRADING_ENABLED`, `PURP_PUBLIC_LIVE_ENABLED`,
`PURP_RESTRICTED_LIVE_ENABLED`, `RPC_URL`, `RAILWAY_PRIVATE_DOMAIN`.

---

## 4. Private signer boundary (verified)

Live:
- `railway domain list --service purp-lighter-signer` → **no domains** (no public
  domain, no public TCP proxy). Reachable only over `RAILWAY_PRIVATE_DOMAIN`.

Code (`services/signer/app/*.py`, proven by the 30-test signer suite):
- `venue_signer.py`: "exposes exactly three operations — create limit-IOC order,
  cancel order, [reduce-only close]"; a withdrawal or transfer **cannot** be
  signed (tests prove their absence).
- `main.py`: request expiry check, replay-nonce protection + idempotent request
  record, subaccount/account-index fencing, `api_key_index`/`market_id` fencing,
  `reduce_only` support.
- `kms.py`: production default "refuses every KMS operation (fail closed)".
- Without a configured signer API key, `/ready` stays false and submission
  returns a typed unavailable response (never a simulated fill).

Denied: withdrawal, transfer, generic message signing, arbitrary tx signing,
arbitrary SDK method, API-key export.

---

## 5. Operator deploy runbook (fail-closed order)

Run from a clean checkout of `0331efe`, linked to `purp-staging` / `staging`.

```bash
# 0) Fix the config blocker (disable the deprecated paper flag on api + worker)
railway variable delete PURP_PAPER_TRADING_ENABLED --service purp-api-plan6a --skip-deploys
railway variable delete PURP_PAPER_TRADING_ENABLED --service purp-worker-plan6a --skip-deploys

# 1) Backup FIRST (dashboard/API): create a manual Postgres16-plan6a backup,
#    wait for completion, record its id + timestamp. Do NOT migrate before this.

# 2) Signer (no DB migration; lowest risk)
railway up --service purp-lighter-signer --detach

# 3) API (migrates on boot to head=agentdeploylive01)
railway up --service purp-api-plan6a --detach

# 4) Worker (never migrates)
railway up --service purp-worker-plan6a --detach
```

Do **not** enable submission. Do **not** register an API key, approve/deposit
USDG, or place an order in this increment.

### Health commands
```bash
railway logs --service purp-api-plan6a
railway logs --service purp-worker-plan6a
railway logs --service purp-lighter-signer
# API health over its private/public domain: GET /health -> {"status":"ok"}
# Deployed readiness (25 checks) — expect RESULT: NOT-READY before operator creds:
python scripts/check_live_testnet_readiness.py
```

### Post-deploy verification (expected)
- Alembic reaches single head `agentdeploylive01`; API `/health` 200.
- Former paper routes → 404; `/jobs/purge-presignal-vault-history` absent.
- Marketplace returns `LIVE_TESTNET_NOT_CONFIGURED` when unconfigured.
- Live execution route exists; OpenAPI has no paper route/enum.
- Readiness `RESULT: NOT-READY`; only credential/operator checks fail (owner
  wallet, gas, USDG balance, api-key-in-signer, api-key registered, allowance,
  collateral, submission-enabled). Engineering checks pass (SDK 1.1.2, endpoint
  profile, signing domain 300, chain 46630, no-paper scan, api/worker health,
  signer private-network health, no public signer endpoint, venue facts,
  no unresolved UNKNOWN command).

---

## 6. Rollback (no DB downgrade required)

Migrations `v1vaultlive01` + `agentdeploylive01` are additive; **do not run an
Alembic downgrade**. To revert a service to its pre-`0331efe` deployment:

```bash
railway redeploy --service purp-api-plan6a     --deployment 23212d4e-9638-43f0-b3dd-835540da1cdc
railway redeploy --service purp-worker-plan6a  --deployment 1caecc73-e867-49a9-8599-fef9f51136c5
railway redeploy --service purp-lighter-signer --deployment 1a75491a-e784-467f-b7b5-423a388af059
# (or `railway rollback` / redeploy the recorded deployment id from the dashboard)
```

---

## 7. Remaining operator actions (only these are acceptable)

1. RH testnet faucet claim → owner ETH (gas) + USDG.
2. Owner-wallet credential provisioning (Privy).
3. Signer-only API-key generation/provisioning (venue key inside the signer only).
4. Operator-authorized API-key registration on Lighter testnet.
5. Operator-authorized USDG approval + deposit.
6. Operator-authorized real Lighter **testnet** known-answer order.

Do not perform mainnet or real-money activity. Do not merge PR #11/#12/#13.

---

## 8. DEPLOYMENT EXECUTED (2026-08-05)

Backup gate satisfied by operator: manual `Postgres16-plan6a` backup, stamp
`2026-08-05 03:34`, size 4.28 GB, status Completed, Locked. Pre-deploy config
fix applied: `PURP_PAPER_TRADING_ENABLED` set `false` (`--skip-deploys`) on
`purp-api-plan6a` + `purp-worker-plan6a` (the `0331efe` code rejects an *enabling*
value at boot; `false` is inert). Deployed in order signer → api → worker from a
clean `git archive HEAD` export (16 MB) linked per-service.

| Service | New deployment ID (SUCCESS) | Rollback (previous) ID |
|---|---|---|
| purp-lighter-signer | `ab6b57fb-7ac7-4c4b-9c4a-9576867fc613` | `1a75491a-e784-467f-b7b5-423a388af059` |
| purp-api-plan6a | `b20d9c67-3291-4be7-b407-a8498b73fa56` | `23212d4e-9638-43f0-b3dd-835540da1cdc` |
| purp-worker-plan6a | `f1864306-8843-4750-977d-c4c5880a0315` | `1caecc73-e867-49a9-8599-fef9f51136c5` |

### Verified
- **Signer:** build installed `lighter-sdk-1.1.2`; uvicorn started on private
  networking; `railway domain list` → **no public domain**. Fail-closed
  (submission + venue-facts false).
- **API:** boot migration on the live staging Postgres 16 ran
  `live14privyauth01 → v1vaultlive01 → agentdeploylive01` (single head), archiving
  the pre-existing legacy paper estate (sanitized counts only: vaults total=3
  paper=3→archived; deployments total=3 paper=3→archived; no signer/venue state
  fabricated). `SimulationModeRejected` did NOT fire. `GET /health` → **200**
  `{"status":"ok"}`. OpenAPI: **no paper routes/enums**, `purge-presignal` absent,
  `AgentStatus` has no paper/shadow. Former paper routes → **404**
  (`/v1/paper-vaults`, `/jobs/purge-presignal-vault-history`). Auth routes healthy
  (`/auth/nonce` 405/422). Live execution route present + fail-closed
  (`POST /v1/live/execution/orders` unauth → **401**).
- **Worker:** built `Dockerfile.worker` (`COPY apps/api/start_worker.py`; CMD
  `python start_worker.py`); genuine live jobs only (agent loop 60s, source
  refresh 3600s); deprecated paper flags logged as **ignored / activate no
  behavior**; no order loop / no paper / simulated / synthetic jobs (all paper
  deployments were archived by the migration, so nothing is claimable).
- **Readiness (`scripts/check_live_testnet_readiness.py`):** `RESULT: NOT-READY`.
  PASS: robinhood chain 46630, endpoint profile, signing domain 300, SDK==1.1.2,
  ROBINHOOD_TESTNET profile, no-paper scan clean, collateral route. FAIL (operator
  creds): owner wallet, gas, USDG balance/allowance, api-key slot/registered,
  collateral balance, submission (disabled). (Local run: signer/api URLs UNKNOWN;
  a staging-internal `railway ssh` run resolves those.)
- **Secret/log scan:** api/worker/signer deploy logs contain no private keys,
  tokens, signatures, or credentials (config guard logs variable *names* only;
  migration logs are sanitized counts).

### Notes / follow-ups
- The deprecated `PURP_PAPER_*` env vars remain set to `false` (inert, warned).
  Optional operator cleanup: delete them (triggers a redeploy of the same image).
- Two unintended CLI mutations occurred during setup and were reverted before the
  real deploy: an accidental public domain on the signer (deleted; re-verified
  zero domains) and an accidental empty project `purp-signer-deploy` (deleted).
  purp-staging was verified intact throughout. The clean per-service deploy used
  `git archive HEAD` exports linked with explicit `--project/--environment/--service`.
