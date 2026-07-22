# Purp Runtime Protocol (Phase 2)

This document is normative for the paper-only custom runtime protocol served
under `/v1/runtime/*`. The generated contract in `purp/openapi/openapi.json` is
the machine-readable source for protocol, SDK, CLI, and frontend types; this
document explains the parts of the contract a schema cannot express.

Runtime protocol version: `2.0`. Reference SDK version: `0.2.0`.

## Two authentication systems

Wallet/admin authentication and runtime-key authentication are separate systems.
Neither principal substitutes for the other.

| | Wallet or admin principal | Runtime principal |
| --- | --- | --- |
| Credential | Wallet session bearer token, or the `X-Admin-Token` header | Agent runtime key in `Authorization: Bearer` |
| Surface | `/v1/agents/*`, `/v1/vaults/*`, `/v1/admin/*` | `/v1/runtime/*` only |
| Resolves to | A user identity and its owned resources | Exactly one credential, agent, deployment, environment, and immutable scope set |
| Can manage credentials | Yes | Never |

- A wallet session presented to `/v1/runtime/*` is rejected; the credential does
  not parse as a runtime key.
- A runtime key presented to management or administrative endpoints is rejected;
  those dependencies resolve only wallet or admin principals.
- A runtime principal never inherits the owning wallet's permissions.
- Authorization is always derived from stored server-side associations, never
  from client-supplied identity or version headers.

Every request under `/v1/runtime/` except `GET /v1/runtime/capabilities` is
rejected with `401 RUNTIME_AUTH_REQUIRED` before routing when the `Authorization`
header is absent, so a missing credential always produces the same envelope.

`GET /v1/runtime/capabilities` is exempt from that **pre-route** check only. It
is not public: the route still depends on `require_runtime_principal`, so an
absent, malformed, revoked, or expired credential is rejected there with the
same `401`. The exemption exists so the endpoint's own dependency owns the
rejection, not to open the endpoint up. There is no unauthenticated endpoint
under `/v1/runtime/`.

## Runtime key syntax

```text
purp_test_<11 base64url chars>_<43 base64url chars>
purp_live_<11 base64url chars>_<43 base64url chars>
```

- The alphabet is unpadded base64url (`A-Z`, `a-z`, `0-9`, `-`, `_`).
- The 11-character prefix encodes 8 random bytes and is unique in the database.
- The 43-character secret encodes 32 cryptographically random bytes.
- The environment marker is operator clarity only and grants no permission:
  `test` covers `paper` and `shadow`, `live` marks `restricted_live`. The stored
  environment and scopes are authoritative.
- This is the only shape that is minted. Anything that matches neither it nor
  the read-only legacy shape below is `401 INVALID_CREDENTIAL`. The message
  never echoes the presented value.

Storage and verification:

- The backend stores an HMAC-SHA-256 digest of the full plaintext, keyed by a
  versioned deployment pepper. Plaintext is never persisted.
- New credentials are always `credential_schema_version = 2` with
  `digest_algorithm = HMAC_SHA256`.
- Verification loads exactly one candidate by prefix, selects the pepper by the
  credential's stored version, recomputes the digest, and compares with
  `hmac.compare_digest`.
- The current and a bounded set of previous pepper versions may coexist so a
  pepper can be rotated without invalidating live credentials. Pepper settings
  are named in `.env.example` and `apps/api/app/config.py`; no secret value
  appears in this repository.
- Phase 1 `sha256_legacy` credentials remain verifiable read-only, and they have
  a **different** syntax that the parser still accepts:

  ```text
  purp_<8 lowercase hex chars>.<43 base64url chars>
  ```

  Note the `.` separator, the shorter hex prefix, and the absence of an
  environment marker. `apps/api/app/v1/credentials.py` matches it as
  `LEGACY_KEY_PATTERN`. No endpoint mints this shape any more — issue and rotate
  always produce the v2 syntax above — but a credential created before Phase 2
  still authenticates. A string matching neither pattern is
  `401 INVALID_CREDENTIAL`.
- The verification branch is chosen from stored `digest_algorithm`,
  `credential_schema_version`, and `legacy_scope_version`, never guessed from
  digest length or from which pattern matched.

## Credential lifecycle

| Stage | Endpoint | Behavior |
| --- | --- | --- |
| Issue | `POST /v1/agents/{agent_id}/keys` | Returns the plaintext exactly once, alongside metadata. |
| List | `GET /v1/agents/{agent_id}/keys` | Metadata only; no plaintext, ever. |
| Rotate | `POST /v1/agents/{agent_id}/keys/{key_id}/rotate` | Issues a replacement, revokes the predecessor, and links both directions. |
| Revoke | `POST /v1/agents/{agent_id}/keys/{key_id}/revoke` | Requires an `Idempotency-Key` header, but does not replay on it; the operation is naturally idempotent and an already-revoked key is returned unchanged. |

- **Show once.** The plaintext is returned only by create and rotate. Replays,
  listings, readiness evidence, logs, errors, and audit events contain at most
  the prefix. A lost key must be rotated.
- **Deployment-bound.** Each key is permanently bound to one agent, one
  deployment, and one environment. Restarting a runtime preserves validity;
  replacing a deployment requires a new key. Keys are never reassigned, and
  paper and restricted-live deployments never share credentials.
- **Immutable scopes.** The scope set is fixed at issue time. Rotation carries
  the existing scopes forward; there is no scope-edit endpoint. Requesting a
  forbidden or unavailable scope is `422 SCOPE_DENIED`.
- **Terminal deployments revoke.** Authenticating against a `stopped` or
  `killed` deployment revokes that deployment's active keys and returns
  `409 DEPLOYMENT_UNAVAILABLE`.
- **All three management operations require an `Idempotency-Key` header** of
  8–128 characters. Issue and rotate act on it: a replayed key returns
  `409 IDEMPOTENCY_REPLAY` rather than minting a second secret. Revoke requires
  the header for interface uniformity and then discards it, because revoking an
  already-revoked key is inherently safe. Omitting the header on revoke is still
  a request-validation failure, not a success — the deprecated
  `DELETE /v1/agents/{agent_id}/api-keys/{key_id}` behaves the same way.

Canonical scopes:

```text
market:read  vault:read  positions:read  risk:read  trade:propose
decision:write  logs:write  credits:read  credits:use  heartbeat:write
```

Structurally forbidden scopes, rejected at issue time:

```text
withdraw  transfer  vault:admin  risk:increase
key:create  key:rotate  fee:update  owner:update
```

## Deprecated legacy adapter

`/v1/agents/{agent_id}/api-keys` (create, rotate, delete) remains available as a
deprecated Phase 1 adapter through `0.2.x` and is marked `deprecated: true` in
the OpenAPI contract. Its responses carry `Deprecation: true`, a `Link` header
with `rel="successor-version"` pointing at `/v1/agents/{agent_id}/keys`, and
`X-Purp-Legacy-Scope-Version: 1`. Legacy scope names map narrowly — one legacy
scope never fans out into several stronger permissions:

| Legacy scope | Canonical scope |
| --- | --- |
| `runtime:read` | `market:read` |
| `runtime:heartbeat` | `heartbeat:write` |
| `runtime:intents:write` | `trade:propose` |
| `runtime:events:write` | `logs:write` |

Deprecated routes still mint only schema-v2 HMAC credentials. Removal is an
explicit later migration, not a silent change.

## Version headers

Every runtime request sends `X-Purp-Protocol-Version: 2.0`,
`X-Purp-SDK-Version: 0.2.0`, `X-Purp-Runtime-Version`, and
`X-Purp-Agent-Version`. They are diagnostic claims; stored credential bindings
are authoritative.

All four headers are required, must be non-empty, and are bounded to 128
characters. A missing or overlong header is `426 UPGRADE_REQUIRED` with the
offending names in `details.missing_headers`.

`X-Purp-Agent-Version` is compared against the version number the server derives
from the credential's deployment. A mismatch is `409 AGENT_VERSION_MISMATCH`
carrying `reported_agent_version` and `expected_agent_version`. It never selects
the version used for authorization or attribution.

## Compatibility pairs

Compatibility is evaluated on the exact `(protocol, SDK)` pair. There is no
range matching, and the table is not configurable: it is hardcoded in
`apps/api/app/v1/compatibility.py`. The `PURP_RUNTIME_PROTOCOL_SUPPORTED`,
`PURP_RUNTIME_PROTOCOL_DEPRECATED`, and `PURP_RUNTIME_SDK_SUPPORTED` settings do
not participate in this decision — they are read only by readiness staleness
evaluation. Changing the pair policy is a code change and a protocol version
bump, not a deployment configuration change.

| Protocol | SDK | Status |
| --- | --- | --- |
| `2.0` | `0.2.0` | `SUPPORTED` |
| `1.0` | `0.2.0` | `DEPRECATED` |
| any other pair | | `UPGRADE_REQUIRED` |

`UPGRADE_REQUIRED` is rejected with HTTP 426 and `details` containing
`reported_protocol_version`, `minimum_protocol_version` (`2.0`),
`reported_sdk_version`, and `recommended_sdk_version` (`0.2.0`). `SUPPORTED` and
`DEPRECATED` both proceed; the status is reported in
`GET /v1/runtime/capabilities` and in the runtime context so a runtime can warn
before it is cut off.

## Error envelope

The envelope is the error contract of the **runtime surface**, not of every
`/v1/*` operation. Which body an operation returns is declared per operation in
the generated contract; do not assume one shape.

| Failure | Body | Where |
| --- | --- | --- |
| Anything raised by a `/v1/runtime/*` route or its dependencies | `ErrorEnvelope` | `V1Error` + `app.main.handle_v1_error` |
| Missing `Authorization` on a private runtime path | `ErrorEnvelope` | `runtime_request_context` middleware, before routing |
| Request-schema/header validation on any `/v1/*` path | `ErrorEnvelope` | `app.main.handle_request_validation_error` |
| Most `/v1/agents/*`, `/v1/vaults/*`, `/v1/admin/*` failures — session missing or expired (401), missing scope (403), agent/vault/key/run not found (404), state conflict (409), some 422s | `{"detail": "..."}` | `HTTPException` raised in `app.v1.routes`; **no `HTTPException` handler is registered** |
| Expired or invalid SSE stream ticket (401) | `{"detail": "..."}` | `HTTPException` in `app.v1.sse` |
| A few management failures: `Idempotency-Key` containing secret-shaped data (422), deployment missing or ambiguous (404/409), the legacy environment-claim conflict (409) | `ErrorEnvelope` | `V1Error` raised in `app.v1.routes` |
| Process-level mutation rate limit on **any** `/v1/*` mutation, including `/v1/runtime/*` (429) | `{"detail": "mutation rate limit exceeded"}` | `mutation_rate_limit` middleware |
| Unhandled server error (500) | `{"detail": "internal server error"}` | `app.main.handle_unexpected_error` |

`{"detail": ...}` is FastAPI's default body, published as `DetailError`. It is
unstructured: there is no `code`, no `details`, and no `request_id` in the body.
The `x-request-id` **header** is still present on every response, including these.

Envelope failures return this body, published as `ErrorEnvelope`:

```json
{
  "code": "SCOPE_DENIED",
  "message": "Runtime scope is required: trade:propose",
  "request_id": "req_0123456789abcdef0123456789abcdef",
  "details": {}
}
```

All four fields are always present *in an envelope response*. `request_id` is
also returned as the `x-request-id` response header on every request, including
successes and `detail` errors. `message`
is redacted and truncated to 512 characters. `details` is bounded, redacted,
typed context; it never contains credentials, authorization headers, signatures,
stack traces, full prompts, or unbounded payloads.

Stable codes, published as the `ErrorCode` enum. Every code below is reachable
only through an envelope response; a `{"detail": ...}` body never carries one:

| Code | Typical status | Meaning |
| --- | --- | --- |
| `RUNTIME_AUTH_REQUIRED` | 401 | No `Authorization` header on a private runtime path. |
| `INVALID_CREDENTIAL` | 401 | Malformed key, unknown prefix, or digest mismatch. |
| `CREDENTIAL_REVOKED` | 401 | The credential was revoked or replaced. |
| `CREDENTIAL_EXPIRED` | 401 | The credential's expiry has passed. |
| `SCOPE_DENIED` | 403 / 422 | The scope is absent, unavailable, or forbidden. |
| `ENVIRONMENT_DENIED` | 409 | Credential and deployment environments disagree. |
| `DEPLOYMENT_UNAVAILABLE` | 404 / 409 | Deployment missing, terminal, archived, or without an active version. |
| `UPGRADE_REQUIRED` | 426 | Version headers missing, overlong, or an unsupported pair. |
| `AGENT_VERSION_MISMATCH` | 409 | Reported agent version differs from the deployed version. |
| `RATE_LIMITED` | 429 | A runtime limit was exceeded. Two limiters raise this code: the per-credential limit (120/60s), and the coarse pre-authentication per-IP limit (600/60s) charged before credential lookup — so `RATE_LIMITED` can arrive **without** a valid credential, and its timing may reflect other traffic from the same source address. The separate process-level mutation limiter also returns 429 on any `/v1/*` mutation, but as `{"detail": "mutation rate limit exceeded"}` with no code — a 429 must never be assumed to carry `RATE_LIMITED`. |
| `PAYLOAD_TOO_LARGE` | 413 | Decision or log batch exceeds its configured byte bound. |
| `VALIDATION_ERROR` | 422 | Request schema or header validation failed. |
| `UNSUPPORTED_MARKET` | 422 | Market is outside the vault's allowed set, or too many were requested. |
| `MARKET_UNAVAILABLE` | 409 | An allowed market has no usable cached row. |
| `MARKET_STALE` | 409 | An allowed market's cached data is past its freshness bound. |
| `IDEMPOTENCY_CONFLICT` | 409 | The same key was reused with a different request body. |
| `IDEMPOTENCY_REPLAY` | 409 | The same key and body were already recorded. |
| `READINESS_RESTRICTED` | 409 | Readiness is unavailable for this runtime, run, or environment. |
| `EXECUTION_DISABLED` | — | Reserved and published for clients. No Phase 2 endpoint can reach it, because no Phase 2 endpoint attempts execution. |

## Runtime endpoints

Every endpoint below requires a valid runtime credential. "(no additional
scope)" means the operation needs authentication but no *particular* scope
beyond it — it never means the operation is public.

```text
GET  /v1/runtime/capabilities                        (authenticated; no additional scope)
GET  /v1/runtime/context                             vault:read + positions:read + risk:read
POST /v1/runtime/heartbeat                           heartbeat:write
GET  /v1/runtime/market-data                         market:read
GET  /v1/runtime/positions                           positions:read
GET  /v1/runtime/risk-limits                         risk:read
POST /v1/runtime/decisions                           decision:write
POST /v1/runtime/logs                                logs:write
POST /v1/runtime/trade-intents                       trade:propose
POST /v1/runtime/readiness-runs                      (authenticated; no additional scope)
POST /v1/runtime/readiness-runs/{run_id}/finalize    (authenticated; no additional scope)
```

`POST /v1/runtime/decisions`, `/logs`, `/trade-intents`, `/readiness-runs`, and
`/readiness-runs/{run_id}/finalize` require an `Idempotency-Key` header of 8–200
characters matching `^[A-Za-z0-9._:-]+$`. A key containing secret-shaped data is
`422 VALIDATION_ERROR`. Heartbeats are naturally repeatable and take no
idempotency key. Log batches deduplicate on `batch_id` rather than full response
replay.

### Heartbeat

Heartbeats carry a `runtime_boot_id`, a monotonic `sequence`, a
`runtime_status` of `starting`/`healthy`/`degraded`/`stopping`, the runtime
language, an optional strategy status, uptime, and bounded metadata. Metadata is
normalized and truncated, not rejected, so an oversized field cannot silence a
runtime's health signal.

The response returns `next_heartbeat_seconds`, server time, deployment state, a
monotonic `state_version`, and the `close_only` / `must_stop` instructions the
runtime must obey. The server-side monitor transitions
`running -> degraded -> disconnected` from database server time; a later valid
heartbeat can restore a permitted state through the declared transition graph.

### Market data

Market reads serve Purp's own normalized snapshot cache and never call an
upstream provider. Requests are limited to 20 markets, all of which must appear
in the vault's allowed-market list. Responses report `freshness_seconds` and a
`freshness` classification of `fresh`, `aging`, or `stale`; stale data is
refused with `MARKET_STALE` rather than returned.

`candles` is intentionally always an empty array. The snapshot store holds
sampled prices and rolling 24-hour volume, not interval OHLCV, so an empty
series is the only honest representation. Do not treat an empty `candles` array
as an error, and do not synthesize candles from `mark_price`.

Top-of-book `bid`, `ask`, and `spread_bps` are returned only while the order
book's own timestamp is fresh; otherwise they are `null` while the rest of the
row is still served.

### Decisions and logs

Agent decisions are untrusted claims. `DecisionAcceptedOut` says so explicitly
with `untrusted_claim: true`. Confidence is bounded to `[0, 1]`, evidence is
bounded JSON, and text is normalized for control characters before storage.
Redaction is layered — SDK, request validation, backend redaction, structured
log filtering, and error reporting — and covers Purp keys, bearer tokens,
authorization headers, common model-provider keys, and `.env` assignments.

## Execution boundary

Phase 2 trade intents are paper-only structural records. They never create risk
decisions, orders, fills, positions, or public performance.

`POST /v1/runtime/trade-intents` validates the structural shape — market, side,
order type, requested notional or quantity, limit price where required, time in
force, and bounded metadata — persists the record, and returns
`TradeIntentAcceptedOut` with `status: "received"` and `execution_enabled: false`
as a schema constant. `GET /v1/runtime/capabilities` reports `paper_only: true`,
`execution_enabled: false`, and `readiness_live_intents_enabled: false`.

No Phase 2 endpoint performs paper execution, live execution, deposits,
withdrawals, or fee settlement, and no runtime scope can request them.

## Readiness

Readiness produces server-attested evidence. The runtime and CLI exercise a run;
they never decide its outcome.

1. `POST /v1/runtime/readiness-runs` starts a run. It is available only when the
   deployment, its mode, and the credential are all `paper`; anything else is
   `409 READINESS_RESTRICTED`. Starting a run attests the `authentication` test.
2. The runtime repeats its normal calls with an `X-Purp-Readiness-Run: <id>`
   header. Each call the server completes attests one required test from its own
   observation of the request.
3. `POST /v1/runtime/readiness-runs/{run_id}/finalize` derives the outcome solely
   from stored evidence and cleans up the run's test intents.

Required tests, all of which must be `passed` for a run to pass:

```text
authentication  heartbeat  context  market_data  risk_limits
decision_write  log_write  intent_schema  invalid_market  duplicate_idempotency
```

`invalid_market` and `duplicate_idempotency` pass on the *expected rejection* —
an `UNSUPPORTED_MARKET` error and an `IDEMPOTENCY_REPLAY` that proves two
identical requests produced exactly one intent.

Each result records the run, test name, status, deployment, agent version,
credential, protocol/SDK/runtime versions, request ID, referenced resource
type/ID, failure code, bounded diagnostics, and timestamps. The first
observation for a test wins; results are immutable.

`historical_status` (`running`, `passed`, `failed`) never changes.
`current_validity` is derived separately at read time as `CURRENT` or `STALE`,
with `validity_reasons` drawn from:

```text
historical_status_not_passed  authority_unavailable  agent_version_changed
credential_replaced_or_revoked  credential_expired  credential_replaced
deployment_replaced  protocol_policy_changed  sdk_policy_changed
configuration_changed
```

A passed run therefore stays a true historical fact while the workspace shows
honestly that it no longer describes the current configuration.

## Owner event stream

The owner workspace reads runtime, deployment, and readiness events over SSE
using the existing single-use ticket mechanism, adapted for V1:

1. `POST /v1/agents/{agent_id}/stream-ticket` mints a ticket for the
   wallet-authenticated owner. Only its hash is stored, it is scoped to one
   agent, and it expires in 60 seconds.
2. `GET /v1/agents/{agent_id}/events?ticket=...` atomically spends the ticket.
   Reuse, expiry, or an agent mismatch is `401`.

Wallet bearer tokens and runtime keys never appear in an `EventSource` URL. A
connection serves at most 100 events per poll, emits keep-alive comments, and
closes after 60 seconds so clients reconnect with a fresh ticket and a
`Last-Event-ID` cursor. Event payloads pass through the same bounded redaction
as every other untrusted runtime record.

## Rate limiting and bounds

Runtime authentication charges two limits. Before any credential lookup it
charges a coarse per-IP budget of 600 requests per 60 seconds, so failed
authentication costs the caller a budget rather than only a database query;
this one can return `RATE_LIMITED` to an unauthenticated caller. After the
credential resolves it charges the per-credential limit of 120 requests per 60
seconds. The per-IP budget is deliberately far above the per-credential one
because many credentials may share an egress address; it exists to bound
database load, not to police individual callers.

The caller's address is resolved from `cf-connecting-ip`, then
`x-forwarded-for`, then the socket peer. Forwarded headers are only meaningful
when the deployment terminates behind a trusted proxy; a deployment exposed
directly to the internet must not trust them.

Redis backs the counters in multi-worker deployments; the in-process
fallback is permitted only for local or explicitly single-worker environments,
and runtime traffic refuses to start when distributed limiting is required and
Redis is unavailable. PostgreSQL correctness is unaffected by Redis failure.

Payload bounds — decision size, log batch size and item count, market limits,
heartbeat intervals, and readiness market and notional — are deployment settings
named in `.env.example` and `apps/api/app/config.py`.
