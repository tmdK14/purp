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

The exporter sorts every JSON key, uses UTF-8, adds one trailing newline, and returns nonzero in check mode when bytes differ. Backend CI runs check mode before tests.

## Versioning and tags

- All new product endpoints start with `/v1/`.
- Custom-runtime endpoints start with `/v1/runtime/` and carry the `runtime` tag.
- V1 administrative endpoints start with `/v1/admin/` and carry the `admin` tag.
- Existing `/launchpad/*`, `/agent/*`, `/auth/*`, `/paper-vaults`, `/marketplace/*`, `/execution/*`, market, wallet, and job paths remain backward compatible.
- No Phase 1 V1 endpoint performs deposits, withdrawals, fee settlement, paper execution, or live execution.

Every V1 state-changing operation requires an `Idempotency-Key` header of 8–128 characters. Explicit OpenAPI enums describe state fields. Financial values are decimal strings in V1 request/response schemas.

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

- Wallet sessions are opaque bearer tokens whose hashes are stored in PostgreSQL.
- Runtime API keys are returned once and stored only as prefix/hash/scopes.
- Runtime keys cannot request custody, withdrawals, transfers, risk administration, or key administration.
- Agent reasoning, confidence, evidence, network messages, and runtime messages are untrusted claims even when authenticated.
- SSE continues to use one-minute, single-use, agent-scoped tickets; wallet bearer tokens never appear in EventSource URLs.
