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

---

## 9. INTERNAL PRIVATE-NETWORK VERIFICATION (2026-08-05)

Read-only verification executed **from inside Railway private networking** via
`railway ssh` (a temporary command attached to each existing service — no
redeploy, no variable change, no new project/domain). **No mutation occurred:**
DB queries ran in a `SET SESSION READ ONLY` connection; the readiness/scan
scripts were streamed to ephemeral `/tmp` and removed; only counts / PASS-FAIL
were printed; no secret value was displayed.

### 9.1 Deployed artifact provenance (exact wording)

Provenance was established by **content hashing the running containers** against
git blobs, not by trusting labels. `git archive` on Windows (`core.autocrlf=true`)
re-encoded the exported tree to **CRLF**, so container files hash to the
CRLF-normalized form of their `0331efe` blobs; after CR-stripping they are
**byte-identical** to `0331efe`.

| Service | Deployment ID | Deployed (local TZ) | Application code |
|---|---|---|---|
| `purp-lighter-signer` | `ab6b57fb-7ac7-4c4b-9c4a-9576867fc613` | 2026-08-05 03:54:57 +06:00 | `services/purp-lighter-signer/app` (`main.py`) == `0331efe`; combined `01d6c80e…` |
| `purp-api-plan6a` | `b20d9c67-3291-4be7-b407-a8498b73fa56` | 2026-08-05 03:57:39 +06:00 | full `app/` tree (481 `.py`) == `0331efe`; combined `a9ecea0b…` (CR-normalized) |
| `purp-worker-plan6a` | `f1864306-8843-4750-977d-c4c5880a0315` | 2026-08-05 04:01:24 +06:00 | full `app/` tree (481 `.py`) == `0331efe`; combined `a9ecea0b…` (identical to API) |

- **Verified application-code baseline:** `0331efecad478003795f100cc23ab3f7e08a0cf9`.
  Commits above it (`6732e96`, `c5ddc46`) are **documentation-only** — their
  `config.py`/`main.py`/`endpoint_profile.py` blobs are byte-identical to `0331efe`,
  so they carry no code into the artifact.
- **Built from a git archive:** yes (per §8; independently corroborated by the
  CRLF line-ending signature in every container file).
- **`PURP_BUILD_COMMIT` is a STALE service variable, NOT the deployed code SHA.**
  API and worker both carry `PURP_BUILD_COMMIT=441fbaa3…`, which is an **ancestor
  of `0331efe`** (older, pre-paper-removal) and does **not** match the deployed
  files. The deployed code was proven to be `0331efe` by hashing, not by this
  label. The signer sets no `PURP_BUILD_COMMIT`.
- SDK: `lighter-sdk==1.1.2` is installed **in the signer** (authoritative signer)
  and the native signer binary is present there. The **API and worker images do
  not ship the venue SDK** (by design — they never sign). Runtime-verified.

### 9.2 25-check readiness run (inside API container, private URLs wired)

Command: repo `scripts/check_live_testnet_readiness.py`, uploaded to `/tmp`, run
with `PURP_SIGNER_BASE_URL=$PURP_SIGNER_URL` (private `.railway.internal`) and
`PURP_API_BASE_URL=http://127.0.0.1:8080`. **Overall: `RESULT: NOT-READY`**
(9 PASS · 11 FAIL · 5 UNKNOWN).

**Probe-contract gap (important, honest finding):** the deployed
`purp-lighter-signer` `/readiness` intentionally exposes only
`{ready, reason, submission_enabled, venue_facts_verified, api_key_configured,
service}`. It does **not** expose the `native_signer_*`, `api_key_present`, or
`unresolved_unknown_count` fields the `0331efe` probe looks for, the API image
omits the SDK, the worker has no HTTP `/health`, and the halt state has no
DB-free getter. Consequently five checks resolve **UNKNOWN/FAIL in the probe**.
Rather than fabricate a PASS, each underlying engineering fact was
**independently verified by direct evidence** (right-most column). None of these
can be turned green without a code change, which would require a forbidden
redeploy.

| Engineering check | Probe result | Resolved (direct evidence) |
|---|---|---|
| API health | **PASS** | `GET /health` 200 (private) |
| Worker health | FAIL (probe hits non-existent `/health/worker`) | **PASS** — worker Online; genuine live loop (`agent loop 60s`, `source refresh 3600s`); no HTTP by design (DB heartbeat mechanism); no order/paper loop |
| Private signer health | **PASS** | `GET /health` 200 over `.railway.internal` |
| Signer no public domain | **PASS** | `railway domain list` → none |
| Signer no public TCP proxy | **PASS** | `railway tcp-proxy list` → none |
| SDK `lighter-sdk==1.1.2` | UNKNOWN (absent in API image) | **PASS** — signer reports `lighter-sdk 1.1.2` |
| Official Robinhood testnet profile | **PASS** | `name=robinhood_testnet chain_id=300` |
| Signing domain `300` | **PASS** | `signing_domain=300` |
| Robinhood chain ID `46630` | **PASS** | live `eth_chainId=46630` |
| Native signer loaded | UNKNOWN (readiness lacks field) | **PASS** — `lighter-signer-linux-amd64.so` present in signer |
| Native signer hash verified | UNKNOWN (readiness lacks field) | **PASS** — sha256 `e18ff6ba…` == pinned `NATIVE_SIGNER_SHA256` (linux-amd64) |
| Global no-paper scan | **PASS** | authoritative local scan on `0331efe`-identical tree = **0 active violations** (the in-container run is non-authoritative/false-clean from a flattened root) |
| Emergency controls | UNKNOWN (no DB-free getter) | **PASS** — DB `live_halt_incidents WHERE resolved=false` = 0 (fail-closed, no active halt) |
| Unresolved UNKNOWN-command | UNKNOWN (readiness lacks field) | **PASS** — DB `live_venue_orders WHERE state='UNKNOWN'` = 0 |

Operator/credential checks (correctly **NOT-READY**, unchanged): owner wallet,
owner ETH (gas), owner USDG balance, signer-only API key, API-key registration,
USDG allowance, deposited collateral, submission-enabled. `signer_readiness`
FAILs as designed (`submission_enabled=False`, `venue_facts_verified=False`).

### 9.3 Signer private verification (deployed `0331efe` code)

- `/health` → `{"status":"ok","service":"purp-lighter-signer"}`.
- `/readiness` → `ready=false`, `reason=LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED`,
  `submission_enabled=false`, `venue_facts_verified=false`, `api_key_configured=false`
  (private key absent). Not ready **because credentials/submission are absent** —
  fail-closed.
- No public Railway domain; no public TCP proxy (both `railway …list` empty).
- Internal auth required: `POST /v1/order` is guarded by `X-Internal-Token`
  (`hmac.compare_digest`); `/health`+`/readiness` are unauthenticated reads.
- Allowed operations = create limit-IOC / cancel / cancel-all / reduce-only close
  only. **Denied by construction** (no route/operation exists, proven by the
  hash-matched `0331efe` code + `_DENIED` set): withdrawals, transfers, generic
  message signing, arbitrary transaction/SDK invocation, API-key export. The
  internal token was never printed.

### 9.4 Read-only database safety inspection (counts only)

Single alembic head `agentdeploylive01` (chain
`live13apikeybind01 → live14privyauth01 → v1vaultlive01 → agentdeploylive01`).

| Count | Value |
|---|---|
| Active paper vault rows (not archived) | **0** |
| Active paper/shadow deployments | **0** |
| Archived legacy vaults | **3** |
| Archived legacy deployments | **3** |
| Unresolved `UNKNOWN` execution commands (`live_venue_orders.state='UNKNOWN'`) | **0** |
| Pending order intents (live + V1) | **0** |
| Submitted-but-unreconciled venue orders | **0** |
| Active emergency halt records | **0** |
| API-key registration bindings (total / pending / registered / failed) | **0 / 0 / 0 / 0** |
| Failed reconciliation records | **0** |

No user IDs, wallet addresses, keys, signatures, DB URLs, or tokens were
selected or printed. **No row was mutated** (read-only session).

### 9.5 No unintended venue activity

No account index and no registered API key exist for this deployment
(`agent_api_keys`=0, `lighter_api_key_bindings`=0, signer `api_key_configured=false`,
no owner address configured). Per protocol the venue-account result is:

**`NOT-READY: account credentials unavailable`**

Corroborating real (non-simulated) DB evidence that this deployment created no
venue activity: `live_venue_orders`=0, `live_order_intents`=0,
`live_emergency_exit_attempts`=0, `live_revocation_records`=0 — i.e. no order
created, no open order, no fill, no collateral movement, no API-key registration.

### 9.6 Deployed configuration (sanitized booleans)

- API/worker: `PURP_PAPER_TRADING_ENABLED` = false; `PURP_PAPER_DEPOSITS_ENABLED`
  / `PURP_PAPER_WITHDRAWALS_ENABLED` = false; `PURP_EXECUTION_ENABLED` = false;
  `PURP_AGENT_LIVE_TRADING_ENABLED` = false; `PURP_PUBLIC_LIVE_ENABLED` /
  `PURP_RESTRICTED_LIVE_ENABLED` = false; `PURP_AGENT_NETWORK_ENABLED` = false.
  `PURP_AGENT_WORKER_ENABLED` = false on API, true on worker (expected).
- No owner/account/api-key/submission credential vars present on API or worker.
- `PURP_SIGNER_URL` resolves to `purp-lighter-signer.railway.internal` (private
  networking); `PURP_SIGNER_INTERNAL_TOKEN` is configured but never displayed.
- Signer: `PURP_LIGHTER_SUBMISSION_ENABLED` = false; `PURP_LIGHTER_VENUE_FACTS_VERIFIED`
  = false; private API key absent; public domains = 0; TCP proxies = 0.

### 9.7 Log & secret scan

Bounded, sanitized capture of API, worker, and signer logs — **0 matches** for
private keys, long hex blobs, credential-bearing DSNs (Postgres/Redis), bearer
tokens, or `internal_token`/`api_key`/`secret` values. Worker logs show the
genuine live loop and deprecated paper flags warned as ignored. API logs show the
sanitized boot-migration counts. Signer logs show `/health`+`/readiness` 200 only.
No owner private key, Lighter private API key, internal signer token, DB URL,
complete auth token, complete signature, or credential-bearing request body was
exposed.

### 9.8 Remaining operator prerequisites (unchanged; not begun)

RH testnet faucet → owner ETH (gas) + USDG · owner-wallet provisioning (Privy) ·
signer-only API-key generation into the signer · operator-authorized API-key
registration on Lighter testnet · USDG approval + deposit · submission enablement
· operator-authorized real Lighter **testnet** known-answer order.

Next increment (named, **not started**): **Operator-authorized Lighter testnet
onboarding**.

---

## 10. AUTHORITATIVE READINESS GATE DEPLOYED (2026-08-05, second deploy)

Deployed SHA: `a49585678788f01452a25e1832f86f53e011a4c0` (CI fully green:
plan6a-verify guards/backend-postgres/signer/lighter-signer + both PG16
matrices). Backup gate: existing locked `Postgres16-plan6a` backup
(`2026-08-05 03:34`, 4.28 GB). No new migrations (head stays
`agentdeploylive01`).

### What changed
- Signer `/readiness` v2 canonical contract (sdk, native-signer sha256,
  profile/signing-domain, fence-configured booleans, build provenance +
  artifact self-verification) + black-box denial suite + new CI job.
- Real worker health: Redis heartbeat (`purp-worker-heartbeat/v1`) written
  every cycle; `GET /health/worker` fails closed on missing/invalid/stale.
- `GET /health/execution` (sanitized safety counts) and `GET /health/build`
  (attestation passthrough + runtime tree-hash self-verification).
- Readiness command: canonical location `apps/api/scripts/` (ships in the API
  image), 25 → 28 fail-closed checks; no-paper proof via build attestation
  against the deployed artifact; cross-service build-provenance check.
- `purp-build-info/v1` attestation written into each deploy context by
  `scripts/make_build_attestation.py`; committed placeholders fail closed.
- Stale `PURP_BUILD_COMMIT` variables deleted from api + worker (provenance is
  now build-derived, never a manual variable).

### Deployments (rollback = previous)

| Service | New deployment (SUCCESS) | Prior rollback ID |
|---|---|---|
| purp-lighter-signer | `42454927-4de6-471f-b8fb-9f03fcc5919a` | `ab6b57fb-…` (restored faithfully as `3827ac9a-…` before the new deploy) |
| purp-api-plan6a | `58d6a5ea-afa2-4907-a8a2-28b5b4d949c2` | `b20d9c67-…` |
| purp-worker-plan6a | `21465c9d-df73-4d15-a42d-5d9bc37f35e7` | `f1864306-…` |

### Deploy incident + mechanics lesson (recorded honestly)
`railway up` uploads the **linked directory**, not the shell cwd. A single
export dir linked once produced three signer deployments built from the repo
root (`Dockerfile.api` → the API image on the signer service; fail-closed,
private-only, own sqlite — no staging data touched). Recovery: the known-good
`0331efe` signer context was rebuilt and verified (`3827ac9a`), then the
corrected v2 signer deployed from an isolated signer-only export
(`/tmp/purp-deploy-signer`, 1 MB context). Rule of record: **one isolated,
individually linked export directory per service** (`purp-deploy-signer`,
`purp-deploy-api`, `purp-deploy-worker`).

### Deployed readiness gate (run inside the API container, private URLs)
`RESULT: NOT-READY` — **17 engineering PASS · 0 UNKNOWN · 0 incorrect FAIL ·
11 operator prerequisites FAIL** (owner wallet, account index, api-key slot,
signer api key, api-key registration, gas, collateral balance,
signer-readiness/venue-facts, submission, owner USDG, allowance).

Engineering PASS highlights: `worker_health: fresh heartbeat`,
`no_paper_scan: attested 0 violations; artifact tree verified`,
`build_provenance: sha a4958567 verified across api/worker/signer`,
`native_signer: loaded; sha256 verified`, `sdk_version: signer
lighter-sdk==1.1.2`, signer private-only (0 domains, 0 TCP proxies).

### Deployed signer black-box denials (no venue interaction)
unauth 401 · wrong token 401 · expired 400 · replay 409 · withdraw/transfer/
sign_bytes/generic_sdk_call/arbitrary_transaction/change_api_key/
create_api_key all 403 · /sign_bytes,/v1/sign,/v1/withdraw,/v1/transfer,
/v1/export-key,/v1/sdk all 404 · unarmed create 503 · no key material in any
response. Worker start command remains the service-level
`python start_worker.py` on the shared `Dockerfile.api` image (venue SDK
deliberately absent from api/worker; signer-only custody preserved).

### Verification suites (all 0 failed)
Backend 2841 passed / 11 skipped · scripts 74 · purp-lighter-signer 47 ·
services/signer 30 · PG16 matrices green · OpenAPI/client drift clean ·
log secret scans clean (api/worker/signer).

Remaining operator prerequisites unchanged (§7). Next increment (named, not
begun): **Operator-authorized Lighter testnet onboarding**.

---

## 11. OPERATOR ONBOARDING — BASELINE RECONFIRMED, HALTED AT OWNER-WALLET GATE (2026-08-05)

### Baseline (§1) — PASS, nothing mutated
Deployed readiness rerun in-network: `RESULT: NOT-READY` with **17 engineering
PASS · 0 UNKNOWN**; only the 11 operator-credential checks FAIL. Verified:
active paper violations 0 · unresolved UNKNOWN commands 0 ·
pending/unreconciled orders 0 · emergency halt clear · submission disabled ·
signer 0 public domains / 0 TCP proxies · API-key bindings 0 · venue orders 0.

Rollback IDs at halt: signer `42454927-4de6-471f-b8fb-9f03fcc5919a` · API
`58d6a5ea-afa2-4907-a8a2-28b5b4d949c2` · worker
`21465c9d-df73-4d15-a42d-5d9bc37f35e7`. Backup `2026-08-05 03:34` (locked).

### Halt reason (§2) — owner wallet is an operator Privy action, and three
### required flows have NO implementation in this repository

| Step | Repository state | Blocker |
|---|---|---|
| Owner wallet | Privy-custodied L1 owner wallet is the intended model (`docs/live-trading/plan6-privy-architecture.md`; `agent_privy_wallets`, `apps/api/app/v1/models.py:185`). No owner wallet exists in staging; no typed settings field holds the owner ADDRESS (the readiness probe only reads env fallbacks / the beta allowlist). | **Operator must create the wallet in the Privy dashboard.** |
| Faucet ETH + USDG | Documented as an operator action (`plan6a-live-order-blockers.md:22-33`). Faucet address is a readiness constant only. | **No claim code exists** — no script, selector or faucet URL in-repo. |
| USDG approve + ZkLighter deposit | Only read-only balance/allowance `eth_call` exists (`app/venues/lighter/collateral_read.py`, readiness #21/#22). Deposit selector explicitly "to be locked from the ABI" (`plan6a-phase3-verified-facts.md:102`). | **No signing path exists** for `approve` or `deposit`. |
| API-key generation + registration | `LighterRegistrationService` + Privy owner-signing / signer-keygen adapters exist and are unit-tested (`app/signer/lighter_registration*.py`). | **No entrypoint wires it** — no route, job or CLI constructs the service, so registration cannot be triggered. |
| Known-answer order | `POST /v1/live/execution/orders` requires a wallet-signature session principal, an authoritative `LiveAgent` binding, an active `EffectiveRiskAuthorization` and an active mandate (`app/api/routes_live_execution.py`). | None of these records exist in staging. |

Nothing in §§3-14 was attempted: no faucet claim, no key generation, no
registration, no approval, no deposit, no venue-facts flag change, no
submission enablement, no order. Staging is byte-identical to §10 and remains
fail-closed.

### Exact operator steps to unblock (no private-key material is ever required)
1. Privy dashboard → the Purp staging app → **Wallets → Create wallet**
   (server/application-controlled). Do **not** export or paste the private key.
2. Record only the **public address**; give it to the engineer to set as the
   owner address env value on the API service (never in Git).
3. Fund that address from the official Robinhood testnet faucet
   (chain 46630) with testnet ETH + USDG. Valueless testnet assets only.
4. Decide the wiring for the three unimplemented flows (registration
   entrypoint; approve/deposit signing) — that is a code increment, not an
   operator action.


---

## 12. ONBOARDING CONTROL PLANE — BUILT & DEPLOYED (2026-08-05)

Deployed SHA `305fb3337b2ca5a93734d05323f1ed0e45e6a4b3` (CI green: plan6a-verify
+ both PG16 matrices). No migration (all tables pre-exist). Stops before faucet,
approval, deposit, submission and order.

### §0 Signer-token rotation (verified before any build)
Operator rotated `PURP_SIGNER_INTERNAL_TOKEN`. Verified WITHOUT printing the
value (one-way fingerprints + live auth): fingerprint changed
`69c84fff… → 50529e657360`; signer==API (authenticated API→signer → 503
fail-closed); old fragment + wrong token → 401; worker is NOT a signer consumer
(only `routes_live_execution` dispatches) so its stale token was removed; signer
0 domains / 0 TCP proxies; submission disabled; logs 0 token fragments; API
artifact intact (`tree_match=true`).

### Redeployed (rollback = previous)
| Service | New deployment | Rollback |
|---|---|---|
| purp-lighter-signer | `3131f18c-3509-4d73-b585-032bf2bcede0` | `91300ec9-…` |
| purp-api-plan6a | `b6f2ef0f-7a62-4675-b43b-0409a94e701e` | `39b0d90a-…` |
| purp-worker-plan6a | `611dd359-463b-4347-bfaf-d0ef71847e3e` | `21465c9d-…` |
(All three redeployed to the same SHA so `build_provenance` stays consistent.)

### What was built
- **Signer** `POST /v1/generate-api-key` (auth + fence, idempotent per slot):
  generates the Lighter keypair inside the isolated signer via the official SDK
  (`lighter.signer_client.create_api_key`), returns PUBLIC material only; the
  private key is held in an opaque per-process store, never returned/logged.
- **apps/api signer HTTP backends** bridging the registration adapters to the
  keygen endpoint; registration submission stays DISABLED (fail-closed) — this
  increment never submits a real registration transaction.
- **Operator CLI** `apps/api/scripts/onboarding_ctl.py` (ships in the API image;
  run via `railway ssh`). Gates: staging-only (exit 3); operator-token
  `hmac.compare_digest` vs `admin_token` (exit 4, token never echoed);
  private-key-shaped input refused (exit 5); `--confirm`/`--approve` required for
  mutations (exit 6). Writes sanitized `AuditEvent` rows; prints sanitized JSON.
  Commands: `status`, `associate-owner-wallet`, `provision-live-agent`,
  `prepare-registration`, `submit-registration`, `reconcile-registration`.
  * owner-wallet association (Privy, testnet-only, idempotent, masked)
  * provisions the smallest complete live-order authorization chain (LiveAgent +
    ACTIVE ownership/subaccount bindings + immutable single-market capped
    `RiskMandateVersion` + ACTIVE `EffectiveRiskAuthorization`) — kept
    NON-executable; withdrawal/transfer not grantable
  * registration wired to `LighterRegistrationService` (dry-run preview, approval
    gate, idempotency, UNKNOWN-blocks-retry). Staging owner signer is
    fail-closed → `OWNER_SIGNING_UNAVAILABLE`; nothing transmitted.
  * read-only `status` → `onboarding_ready: false` (honest)

### Deployed verification
- Readiness (28 checks): `RESULT: NOT-READY` — **17 engineering PASS, 0 UNKNOWN**;
  `build_provenance: sha 305fb333 verified across api/worker/signer`,
  `worker_health: fresh heartbeat`, `no_paper_scan: attested`, `native_signer`
  verified, `sdk 1.1.2`. Only the 11 operator-credential checks FAIL.
- Signer keygen endpoint present + auth-gated (401 without/with wrong token);
  signer 0 public domains / 0 TCP proxies; `submission_enabled=false`.
- Onboarding `status` returns honest NOT-READY (no owner wallet, no binding, no
  key, registration UNREGISTERED, `submission_enabled=false`,
  `unknown_commands=0`). CLI auth gate live-verified (wrong token → exit 4;
  associate without `--confirm` → exit 6).
- `/health/execution`: active_halt=0, unknown_venue_order=0,
  pending_registration=0, submitted_unreconciled=0.
- Secret/log scan across api/worker/signer: 0 private keys, 0 long-hex, 0
  credentialed DSNs, 0 token fragments.

### Disclosed incident (self-corrected)
During live CLI gate-testing I ran an `associate-owner-wallet --confirm` with a
placeholder value (`"seed phrase here"`, which is not an actual BIP39 mnemonic,
so the private-key guard correctly did not flag it) — this created ONE garbage
`agent_privy_wallets` row (agent 1, `0x1111…1111`). It was surgically deleted
(matched on the exact garbage signature; 1 row removed; 0 remaining); the
append-only `audit_events` trail retains both the association and is followed by
this record. Lesson: live verification must exercise ONLY rejection paths, never
`--confirm` mutations. No other state changed.

### Remaining operator actions (next increment, NOT begun)
Create the Privy staging owner wallet + `associate-owner-wallet`; faucet ETH +
USDG; `provision-live-agent`; `generate-signer-key`; provision the signer's
`LIGHTER_API_PRIVATE_KEY` + fenced indices; owner-signed API-key registration;
USDG approve + deposit; verify venue facts; enable submission; one known-answer
order. Named: **Fund, register and collateralize Lighter testnet account**.

---

## 13. TRANSACTION-PATH / CUSTODY INCREMENT — PARTIALLY HALTED + SAFETY HARDENING (2026-08-05)

Goal was "make the onboarding transaction path REAL and restart-safe." Two parts
hit this increment's OWN stop-clauses and are HALTED with evidence (no invention,
no override of a documented deferral); a safe hardening slice was delivered.

### §1 baseline (unchanged, all green)
Signer/API/worker healthy; readiness 17 engineering PASS; submission + venue facts
disabled; UNKNOWN commands 0; pending registration 0; pending/unreconciled orders
0; signer 0 domains / 0 TCP proxies; active paper violations 0; **no owner wallet
(agent_privy_wallets=0), no api-key binding (0), no live_agents (0)**; rotated
signer token authenticates (503), former token rejected (401). Rollback IDs:
signer `3131f18c` · API `b6f2ef0f` · worker `611dd359` (SHA 305fb333).

### HALTED — §2 durable signer-key custody (report, don't build)
Per §2's instruction to STOP if no safe durable mechanism exists. Findings:
- `purp-lighter-signer` has NO `cryptography` dep, NO persistent volume, NO
  master-encryption-key env; generated keys are in-process only (EPHEMERAL).
- The reusable AES-GCM envelope block (`services/signer/app/envelope.py`) is
  GCP-KMS-bound in a DIFFERENT service.
- The repo's own `plan6-signer-custody-threat-model.md` **defers durable custody
  to "Plan 6B"**; a software-KEK-on-volume is only tentatively allowed for
  testnet. Building it (Railway volume + new signer master-key secret + crypto on
  the fail-closed signer) is a security-sensitive change that overrides a
  documented deferral — requires explicit authorization, not an autonomous build.

### HALTED — §3/§4/§5/§6 real Privy L1 signing, registration submit, approve, deposit
Blocked by LIVE-VERIFIED external facts + missing layer (no invention allowed):
- On chain 46630 (verified `eth_chainId=46630`), BOTH the USDG token
  (`0x581f62…`) and the ZkLighter deposit contract (`0x8413Cd…`) return
  **empty bytecode (`eth_getCode → 0x`)** — the contracts are not deployed on
  this testnet. Corroborates `plan4-unresolved-testnet-deposit-decision.md`
  (BLOCKED_REQUIRED).
- The **deposit function selector/ABI is UNVERIFIED in-repo** (only placeholder
  `0x00000000`); the DB `deposit_selector` registry has no VERIFIED row.
- There is **no eth-L1 transaction assembler/broadcaster** — only a Privy
  `sign_hash` (secp256k1) primitive; RLP/EIP-1559 encoding + nonce/gas/broadcast
  do not exist. `PrivyLighterSigner` is deprecated (Lighter orders use a
  Lighter-native key, not a Privy wallet).
The registration submit backend therefore stays **DISABLED (fail-closed)** and the
owner signer stays **FailClosed** → `submit-registration` yields
`OWNER_SIGNING_UNAVAILABLE`, nothing transmitted.

### DELIVERED — safety hardening (unblocked, no real tx, no custody, no secrets)
- **§8 mutation safety** (directly fixes the prior increment's incident):
  `associate-owner-wallet`/`provision-live-agent`/`submit-registration` now
  require an exact confirmation phrase `CONFIRM-TESTNET-STAGING`; reject
  placeholder/dummy addresses (zero, all-same-nibble `0x1111…`, burn `…dead`,
  mis-shaped), placeholder Privy ids (denylist/whitespace/<8 chars), and
  seed/private-key-shaped input in EVERY field — BEFORE any DB write. Regression
  test proves placeholder data creates **0 rows**.
- **Registration prepared-command-hash gate:** `prepare-registration` returns a
  deterministic `prepared_command_hash`; `submit-registration` requires a matching
  hash (+ `--approve` + `--confirm-phrase`) or refuses.
- **CLI dry-run default** + **deployed-smoke lock:** `PURP_ONBOARDING_SMOKE=1`
  refuses ANY mutating subcommand (exit 7) before DB access; read-only commands
  still run. (Deployed smoke verification uses rejection paths only.)
- **§7 faucet (honest):** new read-only `faucet-status` → `FAUCET_ACTION_REQUIRED`
  with a documented note that the Robinhood testnet faucet is a manual
  operator/web action (no in-repo claim endpoint). Never claims assets.
- **§5/§6 planning (honest, read-only):** `approval-plan` (bounded allowance,
  cap 50 USDG, rejects unlimited) and `deposit-plan` return `executable:false`
  with `blocked_reason` (USDG/deposit contracts have no bytecode on 46630; deposit
  selector unverified). No submission.
- **§9 status** expanded: `signer_key_storage_durability=EPHEMERAL_IN_PROCESS
  (deferred to Plan 6B)`, `deposit_tx=BLOCKED_SELECTOR_UNVERIFIED`,
  `faucet=FAUCET_ACTION_REQUIRED`, registration prepared/submitted/confirmed,
  allowance/collateral `unverified`. `onboarding_ready=false`.

### Authorizations required to unblock the next increment
1. **Plan 6B custody decision** — authorize a signer-only durable custody
   mechanism (Railway volume + software/HSM KEK + `cryptography`) or provide KMS.
2. **Verified deposit facts** — the real ZkLighter deposit contract address +
   function selector/ABI on a chain where USDG actually has bytecode (the
   testnet USDG/deposit addresses are not deployed on 46630).
3. **An eth-L1 tx assembler** around Privy `sign_hash` (EIP-1559 encode +
   nonce/gas + broadcast) before any owner-signed L1 transaction.

Next increment (named, NOT begun): **Fund, register and collateralize Lighter
testnet account** — blocked on (1)–(3) above.

### Deployed (SHA `7057d78`, all engineering readiness PASS, RESULT NOT-READY)
| Service | New deployment | Rollback |
|---|---|---|
| purp-lighter-signer | `49c62cba-85b5-4dcb-9f15-c3415c469def` | `3131f18c-…` |
| purp-api-plan6a | `c392ac67-4925-41ac-9f3c-e68c9dd43312` | `b6f2ef0f-…` |
| purp-worker-plan6a | `5a6b1b57-04f7-4dd9-9002-8f81b79a40e6` | `611dd359-…` |

Post-deploy: build_provenance `7057d78b` verified across api/worker/signer;
worker fresh heartbeat; no-paper attested. Onboarding `status` returns the honest
snapshot (`onboarding_ready=false`, durability `EPHEMERAL_IN_PROCESS (Plan 6B)`,
`deposit_tx=BLOCKED_SELECTOR_UNVERIFIED`, `faucet=FAUCET_ACTION_REQUIRED`,
registration_submitted=false). Rejection-only gate checks: mutating w/o
`--confirm-phrase` → exit 6; `PURP_ONBOARDING_SMOKE=1` mutating → exit 7 (no
mutation). Execution safety counts all 0; agent_privy_wallets/bindings/live_agents
all 0; secret/log scan clean across all three. (A one-line PG fix — compare the
VARCHAR `audit_events.resource_id` as a string — was required after the first
deploy of this increment crashed `status` on PostgreSQL; SQLite masked it.)
