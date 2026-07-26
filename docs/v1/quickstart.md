# Purp V1 Quickstart

From a fresh checkout to a running agent that **creates → connects →
heartbeats → submits a paper trade intent**, ending at the accepted terminal
outcome `EXECUTION_DISABLED`. This is paper-only: no real venue, no real money,
no live execution is reachable at any step (see
[`runtime-protocol.md`](runtime-protocol.md#execution-boundary)).

Honest boundary: everything below runs **locally** against a loopback FastAPI on
SQLite. Staging / `docs.purp.win` are **UNVERIFIED** here. No real credential
appears in this document.

## 0. Prerequisites

- Python 3.11+ and `git` (backend, `apps/api`).
- Node.js 20+ (only for the `@purp/agent-kit` CLI path in step 5).
- No PostgreSQL, Redis, or worker process is required for the local flow.

## 1. Install the backend

From the repository root:

```sh
cd apps/api
python -m venv .venv
source .venv/bin/activate           # PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. Configure a safe local environment

The defaults are SQLite and paper-only. Copy the example env and keep the
live/deposit/withdrawal flags at their shipped defaults (`restricted_live_enabled`
and `public_live_enabled` are `false`; see
[`feature-flags.md`](feature-flags.md)):

```sh
cp .env.example .env
```

The only value you must set for a local run is a runtime credential pepper so
credentials can be minted and verified. Any non-empty test value works locally
(never commit a real one); the setting names live in `.env.example` and
`apps/api/app/config.py` (see [`authentication.md`](authentication.md#runtime-credentials)).

## 3. Create the schema and start the API

```sh
alembic upgrade head
uvicorn app.main:app --port 8000
```

Confirm it is up in a second shell:

```sh
curl -s http://127.0.0.1:8000/health
# {"status":"ok", ...}
```

## 4. Provision an agent, deployment, and runtime credential

The full owner-side lifecycle — create agent → create/activate a version →
create a deployment → issue a deployment-bound runtime credential — is
wallet-authenticated (see [`agent-lifecycle.md`](agent-lifecycle.md) and
[`authentication.md`](authentication.md)). For a **clean-environment, no
undocumented steps** reproduction the project seeds those rows in-process and
runs the whole create → connect → heartbeat → paper-intent path for you.

Run the WS6 launch smoke, which reproduces this flow end-to-end against a local
loopback instance (it never prints the plaintext credential):

```sh
python scripts/smoke_launch.py
```

A green run is the canonical clean-env reproduction of the **runtime** path.
Precisely what it does:

- **Owner-side setup (create → version → deploy → key) is SEEDED directly into
  the database** (via the same object graph as `verify_live_sdk`), because those
  four endpoints are wallet-signature authenticated — driving a real wallet
  login is out of scope for an unattended smoke. The smoke does **not** call
  `POST /v1/agents`, `.../versions`, `.../deployments`, or `.../keys` over HTTP.
- **The runtime path IS exercised over real HTTP:**
  `GET /v1/runtime/capabilities` → `GET /v1/runtime/context` →
  `POST /v1/runtime/heartbeat` → `POST /v1/runtime/trade-intents` (paper), which
  returns a structured intent with `execution_enabled: false` and no fill.

The manual owner-side path (the wallet-authenticated `POST /v1/agents`,
`.../versions`+activate, `.../deployments`, `.../keys` sequence) is documented in
[`agent-lifecycle.md`](agent-lifecycle.md); to drive the runtime steps yourself
with a credential you already hold, continue with step 5.

## 5. Connect and run (agent-kit CLI)

The runtime credential is **environment-only** and is never written to disk
(see [`sdk-guide.md`](sdk-guide.md)). Export it and point the CLI at your local
API:

```sh
export PURP_AGENT_API_KEY="purp_test_<prefix>_<secret>"   # from step 4, shown once
export PURP_API_BASE_URL="http://127.0.0.1:8000"
export PURP_AGENT_VERSION="1"
```

PowerShell:

```powershell
$env:PURP_AGENT_API_KEY = "purp_test_<prefix>_<secret>"
$env:PURP_API_BASE_URL  = "http://127.0.0.1:8000"
$env:PURP_AGENT_VERSION = "1"
```

Then, from the `purp-agent-kit` checkout (`npm install && npm run build` once):

```sh
purp connect   # validates the credential, prints agent/deployment/paper_only, stores metadata only
purp test      # runs a server-attested paper readiness run
```

`purp connect` calls `GET /v1/runtime/capabilities`; it reports
`paper_only true` and `execution_enabled false`, and saves **metadata only** —
no credential is stored. See [`sdk-guide.md`](sdk-guide.md) and the agent-kit
[`README`](https://github.com/purp/purp-agent-kit).

## 6. Heartbeat and paper trade intent (raw HTTP)

Every runtime request carries the four version headers
(`X-Purp-Protocol-Version: 3.0`, `X-Purp-SDK-Version: 0.3.0`,
`X-Purp-Runtime-Version`, `X-Purp-Agent-Version`) — see
[`runtime-protocol.md`](runtime-protocol.md#version-headers).

Heartbeat (`heartbeat:write` scope; no idempotency key):

```sh
curl -s http://127.0.0.1:8000/v1/runtime/heartbeat \
  -H "Authorization: Bearer $PURP_AGENT_API_KEY" \
  -H "X-Purp-Protocol-Version: 3.0" -H "X-Purp-SDK-Version: 0.3.0" \
  -H "X-Purp-Runtime-Version: quickstart/0.0.1" -H "X-Purp-Agent-Version: 1" \
  -H "Content-Type: application/json" \
  -d '{"runtime_boot_id":"quickstart-boot-0001","sequence":0,
       "runtime_status":"healthy","runtime_language":"python","uptime_seconds":1}'
```

Paper trade intent (`trade:propose` scope; requires an `Idempotency-Key` of
8–200 chars matching `^[A-Za-z0-9._:-]+$`):

```sh
curl -s http://127.0.0.1:8000/v1/runtime/trade-intents \
  -H "Authorization: Bearer $PURP_AGENT_API_KEY" \
  -H "X-Purp-Protocol-Version: 3.0" -H "X-Purp-SDK-Version: 0.3.0" \
  -H "X-Purp-Runtime-Version: quickstart/0.0.1" -H "X-Purp-Agent-Version: 1" \
  -H "Idempotency-Key: quickstart-intent-0001" \
  -H "Content-Type: application/json" \
  -d '{"client_intent_id":"quickstart-0001","market":"BTC-PERP",
       "action":"open","side":"long","order_type":"market","notional_usd":"100"}'
```

The raw endpoint records a **structured intent** and returns it with
`execution_enabled: false` (execution is off by default — `execution_enabled`
defaults to `False`); the Phase 2 runtime path never executes, so **no order and
no fill** are produced. This is the same paper-only outcome the agent-kit sample
surfaces as `EXECUTION_DISABLED`. Replaying the identical request with the same
`Idempotency-Key` returns the identical response and produces **no** second
effect (`IDEMPOTENCY_REPLAY`; see
[`error-codes.md`](error-codes.md#idempotency)). No fill against a real venue is
ever produced. The full risk/execution model is normative in
[`runtime-protocol.md`](runtime-protocol.md#trade-intents-risk-and-paper-execution)
and [`execution-model.md`](execution-model.md).

## Where next

- [`sdk-guide.md`](sdk-guide.md) — heartbeat loop, intent submission, readiness.
- [`authentication.md`](authentication.md) — wallet login, runtime credentials,
  admin auth.
- [`agent-lifecycle.md`](agent-lifecycle.md) — the full owner-side state model.
- [`error-codes.md`](error-codes.md) — the error catalog and idempotency rules.
