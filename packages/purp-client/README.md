# @purp/client

The **single supported** browser client for the Purp `/v1/live` API. Consumed by
`apps/app` and by `apps/web` where live-agent data is displayed. There are **no
hand-written competing request/response interfaces** anywhere in the frontends —
all types come from the generated OpenAPI schema.

## Generation flow (Decision P9)

```
backend Pydantic schemas
  → scripts/export_openapi.py  →  openapi/openapi.json   (committed, drift-gated)
  → npm run generate           →  src/generated/schema.ts (committed)
  → apps/app + apps/web import @purp/client
```

- `npm run generate` — regenerate `src/generated/schema.ts` from
  `../../openapi/openapi.json` via `openapi-typescript`.
- `npm run check:drift` — CI gate: regenerate to a temp file and fail if it
  differs from the committed output.
- `npm run typecheck` — `tsc --noEmit`; also compile-proves that the contract
  contains **no** signer / KMS / wrapped-credential schema (`_noForbiddenSchemas`).

## Contents (Decision P1)

- generated OpenAPI request/response/error types (`./schema`);
- a thin authenticated fetch client (`createPurpClient`) with bearer auth,
  `Idempotency-Key` header support, environment-aware base URL, and typed
  `PurpApiError` (stable `LiveErrorCode`);
- query-key factories (`liveKeys`) for TanStack Query;
- no signer, KMS, provider, or internal-service types.

## CI requirement

CI must: (1) export the OpenAPI artifact; (2) regenerate this client;
(3) fail on any drift; (4) build both frontend apps; (5) run client contract
tests. The generated file is committed for reproducible builds but is always
regenerated and drift-checked in CI.
