# Purp Agent Vaults V1 Phase 2 Design

Date: 2026-07-22
Status: approved for implementation
Scope: agent lifecycle, runtime authentication, runtime protocol, SDK, CLI, sample agent, and developer onboarding UI

## Baseline

Phase 2 extends the committed Phase 1 foundation. The verified baseline is:

- FastAPI and SQLModel remain the application and persistence layers.
- PostgreSQL is authoritative; SQLite remains a development and migration-test target.
- Alembic revision `4352f7392ef0` is the current head and produces no schema drift.
- FastAPI OpenAPI is the only V1 contract source.
- `purp-app` remains a static Next.js export with wallet authentication and single-use SSE tickets.
- Phase 1 verification passes with 467 backend tests, deterministic OpenAPI generation, TypeScript compilation, and a ten-page static export.

The Phase 1 database document contains an outdated textual revision identifier. Phase 2 documentation will correct it to `4352f7392ef0`; migration behavior is already correct.

## Goals and exclusions

A developer can authenticate with a wallet, transactionally create a complete paper-agent aggregate, issue a show-once runtime key, install locally packed TypeScript packages, connect a custom runtime, heartbeat, read context and normalized market data, submit decisions and logs, validate a trade-intent schema without execution, run server-attested readiness tests, and rotate or revoke the key.

Phase 2 does not implement paper execution, deposits, withdrawals, performance-fee settlement, unrestricted live trading, npm publication, model-provider secret collection, or a separate runtime gateway service.

## Architecture

Phase 2 is a modular extension of the existing FastAPI control plane. Wallet-authenticated principals manage agents, immutable versions, deployments, vault configuration, readiness evidence, and credentials under `/v1/agents/*`. Independently authenticated runtime principals operate only under `/v1/runtime/*` using hashed, peppered, scoped agent keys permanently bound to one agent, deployment, and environment.

Focused services own aggregate creation, credentials, runtime authentication, compatibility, context, heartbeat health, normalized market data, telemetry, trade-intent validation, readiness, idempotency, rate limiting, and redaction. Existing Phase 1 models, wallet authentication, market cache, audit helper, feature flags, launchpad deployment records, and SSE-ticket mechanism are reused.

PostgreSQL owns credentials, lifecycle state, durable idempotency, immutable readiness evidence, and audit history. Redis owns hot distributed rate-limit counters and temporary operational deduplication in multi-worker production. Redis is never a correctness boundary for trade-like operations.

## Authentication boundary

Wallet and runtime authentication are disjoint:

- Wallet session tokens are rejected by `/v1/runtime/*` dependencies.
- Agent API keys are rejected by management and administrative dependencies.
- A runtime principal never inherits permissions from the owning wallet.
- A runtime principal resolves to exactly one credential, agent, deployment, environment, and immutable scope set.
- Runtime credentials cannot administer credentials, withdraw, transfer, administer vaults, increase risk, change fees, or change owners.

Authorization is always derived from stored server-side associations. Client-supplied identity and version headers are claims used only for comparison and diagnostics.

## Transactional agent aggregate

`POST /v1/agents` accepts nested identity, initial version, paper-vault, risk-limit, and draft-deployment configuration. A single database transaction authenticates the wallet, validates identity uniqueness and agent type, validates simulated-USDC vault configuration and platform risk maxima, creates the agent, immutable version one, paper vault, limits, and version-bound draft deployment, appends audit events, and returns the complete aggregate.

Any authorization, validation, constraint, or persistence failure rolls back the entire operation. Credential generation is deliberately separate so aggregate retries cannot expose or duplicate a show-once secret.

The V1 lifecycle API also provides agent reads/edits, version listing/creation/activation, deployment listing/creation, and agent pause/resume. Public reads return only published public agents. Owners and existing administrators retain management access. Activated versions remain immutable.

## Credential design

New key formats are:

```text
purp_test_<prefix>_<secret>
purp_live_<prefix>_<secret>
```

`test` covers paper and shadow. `live` identifies restricted-live credentials for operator clarity, but the marker grants no permission. Stored environment and scopes are authoritative.

- Secrets contain at least 32 cryptographically random bytes.
- Prefixes have sufficient randomness and a database uniqueness constraint.
- The backend stores an HMAC-SHA-256 digest, unique prefix, pepper version, digest algorithm, credential schema version, legacy scope version, replacement lineage, scopes, environment, deployment, expiration, last-used time, creation time, and revocation time.
- New credentials always use `credential_schema_version = 2` and `digest_algorithm = HMAC_SHA256`.
- Verification loads one candidate by prefix, selects the configured pepper by stored version, recomputes the digest, and uses `hmac.compare_digest`.
- Current and previous pepper versions may coexist during controlled rotation.
- Plaintext is returned only for a newly created or rotated key and is never persisted.
- Replays, listings, histories, readiness evidence, logs, errors, and audit events never contain plaintext; logs may include only the prefix.

`PURP_AGENT_KEY_PEPPER` supplies the current secret. A current version setting and bounded previous-pepper map provide rotation. Multi-worker production refuses runtime traffic when secure pepper or required Redis configuration is absent.

Each key is permanently bound to one deployment. Restarting it preserves validity; replacing it requires a new key. Paper and restricted-live deployments never share credentials. Keys cannot be reassigned. Archiving or permanently stopping a deployment revokes its active keys.

Canonical scopes are `market:read`, `vault:read`, `positions:read`, `risk:read`, `trade:propose`, `decision:write`, `logs:write`, `credits:read`, `credits:use`, and `heartbeat:write`. Forbidden scopes are `withdraw`, `transfer`, `vault:admin`, `risk:increase`, `key:create`, `key:rotate`, `fee:update`, and `owner:update`.

`/v1/agents/{agent_id}/keys` is canonical. Phase 1 `/api-keys` routes remain deprecated adapters through `0.2.x`. Legacy mappings are equal or narrower and never fan one scope into several stronger permissions. Deprecated calls emit telemetry and metadata, but deprecated routes still create only schema-v2 HMAC keys.

Phase 1 credentials remain visible to owners as metadata and remain revocable or rotatable. Existing plaintext secrets are never returned again. Legacy verification branches only on stored `digest_algorithm`, `credential_schema_version`, and `legacy_scope_version`; it never guesses from digest length. Compatibility is read/verify-only, instrumented, narrowing, and removed only through an explicit later migration.

## Runtime compatibility

Every runtime request requires `X-Purp-Protocol-Version`, `X-Purp-SDK-Version`, `X-Purp-Runtime-Version`, and `X-Purp-Agent-Version`. The backend derives the authorized agent, deployment, environment, and active version from the credential, then compares the claims. `X-Purp-Agent-Version` never determines authorization or attribution.

Compatibility states are `SUPPORTED`, `DEPRECATED`, and `UPGRADE_REQUIRED`. Unsupported protocol or SDK versions return HTTP 426. An agent-version mismatch returns HTTP 409 with `AGENT_VERSION_MISMATCH`, expected version, and reported version. Operationally important compatibility rejections may be audited; routine successful reads are telemetry only.

## Idempotency, deduplication, and rate limiting

Three mechanisms remain independent:

1. Durable PostgreSQL idempotency records store actor, endpoint, key, request hash, result reference, and response metadata for operations that must not execute twice.
2. Redis or a bounded local cache temporarily suppresses repeated operational work such as healthy heartbeat samples and monitor alerts.
3. Database uniqueness constraints are the final defense against duplicate rows.

Durable idempotency is required for trade intents, key rotation, deployment creation, readiness-run creation/finalization, and financial or lifecycle mutations. Heartbeats are naturally repeatable and do not create durable replay rows. Log batches use batch IDs and uniqueness rather than full response replay.

Redis backs hot global limits and temporary deduplication in multi-worker production. The in-process fallback is permitted only for local or explicitly single-worker environments. Multi-worker runtime traffic refuses startup or is disabled when distributed limiting is required and Redis is unavailable. PostgreSQL correctness remains intact during Redis failure.

## Runtime endpoints

```text
GET  /v1/runtime/capabilities
GET  /v1/runtime/context
POST /v1/runtime/heartbeat
GET  /v1/runtime/market-data
GET  /v1/runtime/positions
GET  /v1/runtime/risk-limits
POST /v1/runtime/decisions
POST /v1/runtime/logs
POST /v1/runtime/trade-intents
POST /v1/runtime/readiness-runs
POST /v1/runtime/readiness-runs/{run_id}/finalize
```

Management endpoints list readiness history and derived current validity for the owner workspace.

### Context

Context returns agent identity without owner information, server-derived active version, deployment mode/status, vault ID, simulated base asset and cash, latest NAV, positions, risk limits, allowed markets/order types, compatibility, relevant feature flags, close-only/stop instructions, and server time. The service uses bounded eager queries and avoids N+1 behavior.

### Heartbeat and monitor

Heartbeat accepts runtime/SDK/language/status/strategy/uptime metadata plus a runtime boot ID and monotonic sequence. It validates compatibility, updates one runtime/deployment projection at a controlled interval, records errors and transitions immediately, and stores periodic healthy samples rather than every request.

The monitor uses database server time, current state, heartbeat timestamp, and monotonic `state_version`. Guarded updates transition `running -> degraded -> disconnected`. Only the worker receiving the updated row may append the event. A uniqueness constraint on deployment, transition, and state version prevents duplicate events. A valid later heartbeat may restore a permitted state through the declared graph.

### Market data

Market reads reuse Purp's normalized tables and shared cache and never call upstream providers. Responses include market, timeframe, bounded candles, mark, bid, ask, spread, volume, funding, open interest, price change, timestamp, source, freshness age, and classification. Requests respect vault-allowed markets, distinguish unsupported/unavailable/stale data, share cached public results, and apply hot read limits.

### Decisions, logs, and redaction

Agent decisions remain untrusted claims. Confidence is constrained to zero through one, optional intent linkage is validated, evidence is bounded JSON, and text is normalized for control characters and safe rendering.

Logs support bounded batches and levels. Batch IDs provide deduplication. Redaction is defense in depth:

```text
SDK redaction -> request validation -> backend redaction -> structured log filtering -> error-reporting redaction
```

Detection covers Purp keys, bearer tokens, authorization headers, common model-provider keys, and `.env` secret assignments without over-redacting ordinary IDs, agent names, or public wallet addresses.

### Structural trade intents

Trade intents are schema-validated, idempotent, paper-only records. They do not create risk decisions, orders, fills, or execution. Responses explicitly state that execution is disabled until Phase 3.

Readiness uses a dedicated approved paper market. Its sequence is schema validation, expected invalid-market rejection, duplicate-idempotency verification, optional isolated paper execution only in a later phase, and deterministic cleanup. Test intents are small, tagged by readiness-run ID, excluded from public performance, and unavailable to restricted-live automated tests.

## Readiness evidence

Readiness uses immutable `readiness_runs` and `readiness_results`. The CLI starts and exercises a run but never decides outcomes. The backend derives results from server-attested evidence.

Each result records run, test name, status, deployment, agent version, credential, protocol/SDK/runtime versions, request ID, referenced resource type/ID, failure code, bounded diagnostics, and timestamps. Evidence references the authenticated credential, accepted heartbeat event, successful market read, persisted decision/log, expected invalid-market rejection, and two duplicate requests that produced exactly one intent.

Historical results never change. Current validity is derived separately as `CURRENT` or `STALE`. It becomes stale after version activation, deployment replacement, tested-credential replacement, protocol requirement change, material risk-limit change, required market-access change, or SDK deprecation/withdrawal.

## SSE, audit, and telemetry

The owner workspace reuses the one-minute, single-use, agent-scoped SSE ticket through a V1 adapter. Wallet tokens never enter query parameters or stream URLs. Runtime heartbeat/status/readiness events are added without changing the security model.

Audit covers security-sensitive and administrative changes. Routine context/market reads, heartbeats, logs, and metrics are runtime telemetry. Readiness evidence persists only for calls associated with an active run.

## Error contract

Errors use `code`, `message`, `request_id`, and bounded typed `details`. Compatibility errors contain reported/minimum protocol and recommended SDK versions. Agent-version conflicts contain expected/reported versions. Details never contain credentials, authorization headers, signatures, stack traces, full prompts, or unbounded payloads.

Stable codes cover missing/invalid/revoked/expired credentials, scope or environment denial, deployment denial, compatibility, version mismatch, rate limiting, payload size, unsupported/stale/unavailable markets, idempotency conflicts, readiness restrictions, and execution disabled.

## Database migration

One additive revision extends credentials and deployments and creates durable idempotency plus immutable readiness evidence.

Credential fields include `digest_algorithm`, `pepper_version`, `credential_schema_version`, `legacy_scope_version`, `replacement_key_id`, and `replaced_key_id`. Deployment fields include protocol/runtime/SDK/language claims, boot ID, sequence, projection timestamps, operational metadata, and `state_version`. Runtime events gain credential/request/readiness references, log batch IDs, and transition uniqueness.

New tables are durable idempotency records, readiness runs, and readiness results. Constraints and indexes cover request scope, result lookup, immutable evidence, transition uniqueness, and log-batch deduplication.

Migration tests exercise upgrade, supported fixture downgrade, and re-upgrade. Security/readiness evidence is not silently discarded. If populated evidence makes production downgrade unsafe, the migration documents forward-fix rollback and refuses destructive downgrade rather than claiming artificial reversibility.

## OpenAPI and protocol generation

FastAPI OpenAPI remains authoritative. `@purp/protocol` separates generated and curated files:

```text
packages/protocol/src/
  generated/types.ts
  generated/schemas.ts
  errors.ts
  compatibility.ts
  headers.ts
  index.ts
```

`generated/` comes only from OpenAPI and carries do-not-edit warnings. Backend error schemas/codes appear in the contract where possible. Curated compatibility constants have contract tests against backend capabilities. The protocol package contains no transport, Node-specific behavior, or CLI helpers.

## SDK design

`@purp/sdk` `0.2.0` exports a `PurpAgent` with `connect`, `getContext`, `sendHeartbeat`, `startHeartbeat`, `getMarketData`, `getPositions`, `getRiskLimits`, `writeDecision`, `writeLogs`, and `submitTradeIntent`.

`connect()` validates configuration, calls context, verifies compatibility and attribution, caches only safe short-lived context, and returns a typed result. It does not implicitly start heartbeat, submit readiness evidence, open SSE, persist the key, or retry indefinitely.

`startHeartbeat()` owns an explicitly stoppable lifecycle. The SDK provides timeouts, abort support, GET-only bounded backoff, no unsafe mutation retries, idempotency helpers, structured `PurpError`, request-ID capture, version headers, secret-safe diagnostics, and strict TypeScript.

Conditional exports provide ESM, CommonJS, and declarations. External projects verify both `import` and `require`. Mutable singleton state is avoided, source maps reference packaged files, and the minimum Node version is documented.

## CLI design

`@purp/cli` `0.2.0` exposes `purp init`, `connect`, `test`, `run`, `status`, and `doctor`.

The API key remains only in an environment variable, process memory, or future OS keychain. It is never written to project config, history, starters, debug output, browser storage, or plaintext user config. `connect` writes restrictive-permission nonsecret metadata containing API URL, IDs, environment, prefix, and protocol version.

Process launching uses executable plus argument arrays, never constructed shell commands. Tests cover SIGINT, SIGTERM where supported, Windows termination, child cleanup, exit-code forwarding, paths with spaces, Windows/POSIX separators, `npm` versus `npm.cmd`, and executable resolution.

## Packages and clean-install verification

`purp-agent-kit` is an npm workspace monorepo at `0.2.0`:

```text
@purp/protocol -> @purp/sdk -> @purp/cli
                              -> examples/basic-agent
```

It contains `packages/protocol`, `packages/sdk-typescript`, `packages/cli`, `examples/basic-agent`, a minimal `apps/desktop` shell, and documentation.

Packed manifests use exact external dependencies (`@purp/protocol: 0.2.0`, `@purp/sdk: 0.2.0`) and contain no `workspace:`, absolute paths, `file:../`, monorepo-only runtime dependencies, or development packages under `dependencies`.

Verification runs `npm pack`, inspects manifests, installs all tarballs together into temporary projects outside the monorepo, verifies ESM and CommonJS SDK imports, runs the CLI shebang, generates/installs/compiles a starter, and exercises the sample against deterministic fixtures. Executable permissions must survive packaging. Nothing is published in Phase 2.

## Sample agent

The deterministic sample connects, explicitly starts heartbeat, reads context and one approved market, computes a documented non-predictive signal, records an untrusted decision, submits a unique test-tagged paper intent, handles execution-disabled responses, writes redacted logs, and shuts down cleanly. It makes no profitability claims.

Readiness intents are isolated from public performance, linked to a run, idempotent, paper-only, and deterministically cleaned up. Restricted-live credentials cannot run automatic readiness trade tests.

## Frontend

The static app adds `/developer/create` and `/developer/agent?id=`. Isolated V1 components implement aggregate creation, setup checklist, vault/risk review, show-once credentials, install commands, runtime heartbeat/compatibility, immutable readiness history plus current validity, key rotation/revocation, and documentation links. Public pages do not load these workspace components.

Keys exist only in component memory. Refresh/navigation removes them. They never enter query parameters, persisted route state, analytics, error reporting, SSE URLs, or automatic clipboard writes. Explicit actions are Copy once, Download `.env` once, Confirm saved, and Rotate because lost. The UI warns: "This key will not be shown again. Losing it requires rotation."

The UI reuses wallet authentication, generated types, mutation no-retry behavior, and single-use SSE tickets. Static export is preserved and unrelated surfaces are not redesigned.

## Verification

Backend tests cover aggregate rollback, ownership/public authorization, immutable versions, credential entropy and peppering, constant-time verification, scopes, legacy narrowing, revocation/rotation/expiration, last-used throttling, runtime errors, compatibility, heartbeat concurrency, transition uniqueness, context query bounds, stale/unavailable cached market data, decision/log limits and redaction, structural intents, idempotency, readiness evidence/staleness, SSE tickets, migrations, and OpenAPI drift.

Agent-kit tests cover protocol drift, SDK success/errors/timeouts/retries/abort/request IDs, heartbeat lifecycle, redaction, CLI commands, Windows/POSIX behavior, sample integration, package contents, exact dependencies, ESM/CommonJS, shebang permissions, external tarball installs, starter compilation, and shutdown.

Frontend Playwright tests cover aggregate creation, show-once credentials, loss/rotation, runtime status, readiness history/current staleness, paper labels, and exclusion from browser persistence. TypeScript compilation and static export remain release gates.

## Configuration and rollout

New configuration covers current/previous key peppers and versions, Redis URL/required mode, runtime limits, supported/deprecated versions, heartbeat intervals, payload limits, readiness test market/size, and platform risk maxima. Production settings fail closed; `.env.example` contains no real secrets.

Canonical `/keys` and `/v1/runtime/*` ship before deprecated adapters are removed. Existing `/launchpad/*` behavior remains. New keys always use schema v2. Existing credentials expose metadata only and can be rotated to v2.

Backend contract changes land before downstream drift checks. Npm publication, live readiness trades, paper execution, deposits, withdrawals, and fees remain later release gates.

## Risks

- PostgreSQL concurrency requires integration verification beyond SQLite.
- Multi-worker runtime traffic requires Redis; local fallback is not distributed protection.
- Backend, protocol, SDK, CLI, and frontend artifacts require disciplined ordering.
- The frontend has pre-existing user-owned changes, so Phase 2 work must remain isolated and selectively staged.
- Dual-module packaging and Windows child processes require external clean-environment tests.
- Legacy credential support increases auth complexity and must be removed explicitly after `0.2.x`.
