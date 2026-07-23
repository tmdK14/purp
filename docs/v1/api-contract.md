# Purp V1 API Contract

## Source of truth

FastAPI's checked-out `app.main:app` is the only API schema source. The deterministic artifact is:

```text
purp/openapi/openapi.json
```

Generate or verify from `purp`:

```bash
python scripts/export_openapi.py
python scripts/export_openapi.py --check
```

The exporter sorts every JSON key, uses UTF-8, adds one trailing newline, and returns nonzero in check mode when bytes differ. `--check` against the committed `openapi/openapi.json` is a mandatory release gate — the drift check runs in the test suite (`app/tests/test_openapi_contract.py::test_committed_openapi_contract_is_not_drifted`), so any code/contract divergence fails the suite until the contract is regenerated.

Current frozen Phase 3 contract:

| | |
| --- | --- |
| `purp/openapi/openapi.json` SHA-256 | `d85fbfe9c8f8b00288ea1bfa1e0daf4c4f585faa21cdb8b59d3438ac298baf6b` |
| Size | 610,696 bytes |

## Versioning and tags

- All new product endpoints start with `/v1/`.
- Custom-runtime endpoints start with `/v1/runtime/` and carry the `runtime` tag.
- V1 administrative endpoints start with `/v1/admin/` and carry the `admin` tag.
- Existing `/launchpad/*`, `/agent/*`, `/auth/*`, `/paper-vaults`, `/marketplace/*`, `/execution/*`, market, wallet, and job paths remain backward compatible.
- No V1 endpoint performs deposits, withdrawals, fee settlement, or real-venue execution. In Phase 3 a live trade intent is executed through the risk engine to a simulated **paper** fill (`execution_mode` is always `paper` or `shadow`); a readiness-run intent stays a structural record and never executes. Response financial fields on the V1 execution and ledger schemas are decimal strings with no float in any stored or returned value; the legacy launchpad `PositionOut` (reused by the position reads) still carries `number`-typed fields and is deferred debt.

Every V1 state-changing operation requires an `Idempotency-Key` header: 8–128 characters on wallet-authenticated management endpoints, 8–200 characters matching `^[A-Za-z0-9._:-]+$` on runtime endpoints. `POST /v1/runtime/heartbeat` is naturally repeatable and takes none. Explicit OpenAPI enums describe state fields. Financial values are decimal strings in V1 request/response schemas.

## Phase 3 runtime surface

The runtime protocol is normatively specified in [`runtime-protocol.md`](runtime-protocol.md). In summary:

```text
GET  /v1/runtime/capabilities                        POST /v1/runtime/logs
GET  /v1/runtime/context                             POST /v1/runtime/trade-intents
POST /v1/runtime/heartbeat                           GET  /v1/runtime/trade-intents/{intent_id}
GET  /v1/runtime/market-data                         GET  /v1/runtime/orders/{order_id}
GET  /v1/runtime/positions                           POST /v1/runtime/readiness-runs
GET  /v1/runtime/risk-limits                         POST /v1/runtime/readiness-runs/{run_id}/finalize
POST /v1/runtime/decisions
```

A live trade intent runs `intent -> 25-rule risk engine -> paper execution`. A risk rejection is `422 RISK_REJECTED` carrying `details.rejection_code` (one of the 21 stable risk codes) with the intent durably `rejected`; an adapter failure after approval is `502 EXECUTION_FAILED`. Trade intents use the `action` (`open`/`increase`/`reduce`/`close`) × `side` (`long`/`short`) vocabulary — never buy/sell.

Owner-side management adds agent versions, deployments, pause/resume, credential create/list/rotate/revoke under `/v1/agents/{agent_id}/keys`, readiness history under `/v1/agents/{agent_id}/readiness-runs`, and the SSE ticket/event pair.

A paused agent's runtime may submit nothing: the pause revokes runtime authority, so there is no runtime reduce path under pause. The vault owner's reduce-only closing path — `POST /v1/agents/{agent_id}/positions/{market}/close` — works regardless of agent/deployment pause state and any close-only risk state, because an owner shutting down risk must never be trapped by their own pause. It requires an `Idempotency-Key`, skips the 25-rule risk engine (an owner's risk-reducing override), and records no risk decision (the intent's decision reads as `null`).

Every runtime request carries `X-Purp-Protocol-Version`, `X-Purp-SDK-Version`, `X-Purp-Runtime-Version`, and `X-Purp-Agent-Version`. Phase 3 freezes compatibility on a single pair: protocol `3.0` with an SDK in the `0.3.x` series is supported, and every other protocol or SDK — including the frozen-out Phase 2 protocol `2.0` — returns `426 UPGRADE_REQUIRED` with an actionable message and `minimum_protocol_version` / `recommended_sdk_version` in `details`.

`/v1/agents/{agent_id}/api-keys` remains as a deprecated Phase 1 adapter through `0.2.x`. It is marked `deprecated: true` in the contract and is not removed.

## Error bodies

There are two error bodies, and the contract declares which one each operation returns. Do not assume a single shape.

`ErrorEnvelope` — the structured body:

| Field | Notes |
| --- | --- |
| `code` | A value of the published `ErrorCode` enum. |
| `message` | Redacted and truncated to 512 characters. |
| `request_id` | Also returned as the `x-request-id` header on every response. |
| `details` | Bounded, redacted, typed context; never credentials or stack traces. |

`DetailError` — FastAPI's default `{"detail": "..."}` body. Unstructured: no `code`, no `details`, no `request_id` in the body (the `x-request-id` header is still present).

Where each applies:

- **`/v1/runtime/*` operations publish `default: ErrorEnvelope`.** Every failure raised by those routes and their dependencies is a `V1Error`, so the envelope is their genuine catch-all.
- **`/v1/agents/*`, `/v1/vaults/*`, and `/v1/admin/*` operations publish no `default`.** They raise `HTTPException`, and the application registers no `HTTPException` handler, so 401/403/404/409 and several 422s return `DetailError`. A handful of failures on this surface do return the envelope — `Idempotency-Key` content validation, deployment resolution, and the legacy environment-claim conflict — which is why their published `422` is `anyOf: [ErrorEnvelope, DetailError]`.
- **Every `/v1/*` operation publishes `500: DetailError`**, from `app.main.handle_unexpected_error`.
- **Every `/v1/*` mutation publishes `429`.** On the management surface it is `DetailError` from the process-level `mutation_rate_limit` middleware. On the runtime surface it is `anyOf`, because the per-credential runtime limiter returns `RATE_LIMITED` in an envelope while the process-level limiter can still trip first with `detail`.

These bodies come from exception handlers and middleware rather than route return types, so FastAPI cannot infer them; `app.main.versioned_openapi` attaches them to the generated document per operation. It changes no request or response behavior.

The deprecated `/v1/agents/{agent_id}/api-keys` operations additionally publish `Deprecation`, `Link` (`rel="successor-version"`), and `X-Purp-Legacy-Scope-Version` as documented response headers on their success responses.

## Frontend generation

`purp-app` pins `openapi-typescript` to `7.13.0` and keeps generated declarations in:

```text
purp-app/lib/generated/api-schema.d.ts
```

Commands from `purp-app`:

```bash
npm run api:generate
npm run api:check
```

`api:generate` copies the sibling backend artifact to `purp-app/openapi/openapi.json` and regenerates declarations. Set `PURP_OPENAPI_PATH` when `purp` is not checked out beside `purp-app`. `api:check` verifies both the backend artifact copy and generated declaration bytes.

The generated file carries a do-not-edit header. New V1 response interfaces must not be copied into `lib/types.ts`. `lib/api.ts` wraps generated schemas while retaining the established request policy: every request times out, GET requests may retry with backoff, and mutations never retry automatically.

## Credential and trust semantics

- Wallet/admin authentication and runtime-key authentication are separate systems. A wallet session is rejected by `/v1/runtime/*`, a runtime key is rejected by management and admin endpoints, and neither principal substitutes for the other.
- Wallet sessions are opaque bearer tokens whose hashes are stored in PostgreSQL.
- Runtime keys have the fixed syntax `purp_(test|live)_<11 base64url chars>_<43 base64url chars>`. They are shown once, stored as an HMAC-SHA-256 digest under a versioned pepper plus prefix/scopes/environment, have immutable scopes, and are permanently bound to one deployment.
- Runtime keys cannot request custody, withdrawals, transfers, risk administration, or key administration.
- Agent reasoning, confidence, evidence, network messages, and runtime messages are untrusted claims even when authenticated.
- SSE continues to use one-minute, single-use, agent-scoped tickets; wallet bearer tokens and runtime keys never appear in EventSource URLs.
