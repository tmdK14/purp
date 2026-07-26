# Purp V1 SDK Guide (`@purp/agent-kit`)

How to build and run a paper agent against the Purp V1 runtime using the
TypeScript agent kit. The kit is **paper-only**: trade intents never place real
orders. The authoritative protocol is [`runtime-protocol.md`](runtime-protocol.md);
the reference SDK version is `0.3.0` for runtime protocol `3.0`.

The `@purp/agent-kit` monorepo ships four packages
([README](https://github.com/purp/purp-agent-kit)):

- `@purp/protocol` — the frozen generated contract and compatibility constants.
- `@purp/sdk` — runtime transport (ESM + CommonJS).
- `@purp/cli` — `purp` local setup, connect, readiness, status, diagnostics.
- `examples/basic-agent` — an SDK-only deterministic sample (no CLI dependency).

## Install & build

Requires Node.js 20+. From the agent-kit checkout:

```sh
npm install
npm run build
```

## Configure the credential (environment only)

The runtime credential is read from the process environment and is **never
written to disk** — `purp connect` stores connection *metadata only* (agent id,
deployment, key prefix), never the secret.

```sh
export PURP_AGENT_API_KEY="purp_test_<prefix>_<secret>"   # issued once; see authentication.md
export PURP_API_BASE_URL="http://127.0.0.1:8000"          # or https://api.purp.trade
export PURP_AGENT_VERSION="1"
export PURP_RUNTIME_VERSION="my-agent/0.1.0"
```

PowerShell uses `$env:NAME = "..."`. Keep the key out of source, package
metadata, logs, and any committed env file. Redaction is layered across the SDK,
request validation, and backend, but env-only handling is the first line of
defense (see [`authentication.md`](authentication.md#purp_agent_api_key-and-redaction)).

## Connect

```sh
purp connect
```

`connect` calls `GET /v1/runtime/capabilities`, validates the credential, and
prints the resolved agent, version, deployment mode, `paper_only`, and
`execution_enabled` (`false`). It persists metadata to the config dir with the
credential redacted. See [`quickstart.md`](quickstart.md) for the full
create → connect → heartbeat → paper-intent walkthrough.

## Heartbeat loop

An agent process keeps a deployment healthy by sending `POST
/v1/runtime/heartbeat` on the cadence the server returns. Each heartbeat carries
a `runtime_boot_id`, a monotonic `sequence`, a `runtime_status`
(`starting`/`healthy`/`degraded`/`stopping`), the runtime language, uptime, and
bounded metadata. The response returns `next_heartbeat_seconds`, deployment
state, a monotonic `state_version`, and the `close_only`/`must_stop`
instructions the runtime must obey. Heartbeats take **no** `Idempotency-Key`
(they are naturally repeatable). Details:
[`runtime-protocol.md`](runtime-protocol.md#heartbeat).

The `examples/basic-agent` sample wires this loop for you: it connects, starts a
heartbeat, reads the first allowed market, records a deterministic decision,
submits a paper trade intent, writes a redacted completion log, and stops the
heartbeat in a `finally` block (`SIGINT`/`SIGTERM` use the same idempotent stop).

## Submit a trade intent

`POST /v1/runtime/trade-intents` requires the `trade:propose` scope and an
`Idempotency-Key` (8–200 chars, `^[A-Za-z0-9._:-]+$`). Intents use the
`action` (`open`/`increase`/`reduce`/`close`) × `side` (`long`/`short`)
vocabulary — never buy/sell. The accepted terminal outcome for the paper flow is
`EXECUTION_DISABLED`; a replay with the same key returns the identical response
with no second effect. Idempotency and error handling:
[`error-codes.md`](error-codes.md#idempotency). Payload example:
[`quickstart.md`](quickstart.md#6-heartbeat-and-paper-trade-intent-raw-http).

## Readiness session

Readiness produces **server-attested** evidence — the runtime and CLI exercise a
run but never decide its outcome:

```sh
purp test
```

This starts `POST /v1/runtime/readiness-runs` (available only when the
deployment, its mode, and the credential are all `paper`), repeats the normal
calls with an `X-Purp-Readiness-Run` header so each attests one required test,
then `POST .../finalize` derives the outcome solely from stored evidence. The
required tests and validity semantics are in
[`runtime-protocol.md`](runtime-protocol.md#readiness).

## Verify packed artifacts

```sh
npm test
npm run build
npm run pack:verify
```

`pack:verify` installs local tarballs into clean consumers under the OS temp
directory (no registry, no workspace links) and checks ESM, CommonJS, the CLI
bin, and the sample lifecycle against a deterministic local fixture. See the
agent-kit [`docs/quickstart.md`](https://github.com/purp/purp-agent-kit/blob/main/docs/quickstart.md).
