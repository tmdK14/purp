# Purp V1 Error Codes & Idempotency

The stable error contract for SDK and CLI consumers. Codes are the `ErrorCode`
enum in `app/v1/errors.py`; the structured body is `ErrorEnvelope`. This page is
the catalog plus the idempotency and rate-limit rules an SDK must implement.

## Two error bodies

There are **two** bodies, and the generated contract
([`api-contract.md`](api-contract.md#error-bodies)) declares which one each
operation returns — do not assume a single shape.

- **`ErrorEnvelope`** (structured): `code`, `message` (redacted, ≤512 chars),
  `request_id`, `details` (bounded, redacted). All four fields are always
  present. Built by `V1Error` + `app.main.handle_v1_error`. Every `/v1/runtime/*`
  failure uses this.
- **`DetailError`** (`{"detail": "..."}`): FastAPI's default. No `code`, no
  `details`, no `request_id` in the body. Most `/v1/agents/*`, `/v1/vaults/*`,
  `/v1/admin/*` failures (401/403/404/409, some 422) return this because those
  routes raise `HTTPException` and no `HTTPException` handler is registered.

Only an **envelope** response ever carries an `ErrorCode`; a `{"detail": ...}`
body never does. **A 429 must never be assumed to carry `RATE_LIMITED`** — the
process-level mutation limiter returns `{"detail": "mutation rate limit
exceeded"}` with no code. On every response, including both bodies, the
`x-request-id` **header** is present.

## Code catalog (`ErrorCode`)

The runtime subset is normative in
[`runtime-protocol.md`](runtime-protocol.md#error-envelope). Full enum from
`app/v1/errors.py`:

### Runtime protocol

| Code | Typical status | Meaning |
| --- | --- | --- |
| `RUNTIME_AUTH_REQUIRED` | 401 | No `Authorization` header on a private runtime path. |
| `INVALID_CREDENTIAL` | 401 | Malformed key, unknown prefix, or digest mismatch. |
| `CREDENTIAL_REVOKED` | 401 | The credential was revoked or replaced. |
| `CREDENTIAL_EXPIRED` | 401 | The credential's expiry has passed. |
| `SCOPE_DENIED` | 403 / 422 | The scope is absent, unavailable, or forbidden. |
| `ENVIRONMENT_DENIED` | 409 | Credential and deployment environments disagree. |
| `DEPLOYMENT_UNAVAILABLE` | 404 / 409 | Deployment missing, terminal, archived, or without an active version. |
| `UPGRADE_REQUIRED` | 426 | Version headers missing/overlong, or an unsupported protocol/SDK pair. |
| `AGENT_VERSION_MISMATCH` | 409 | Reported agent version differs from the deployed version. |
| `RATE_LIMITED` | 429 | A runtime limiter was exceeded (see below). |
| `PAYLOAD_TOO_LARGE` | 413 | Decision or log batch exceeds its configured byte bound. |
| `VALIDATION_ERROR` | 422 | Request schema or header validation failed. |
| `UNSUPPORTED_MARKET` | 422 | Market outside the vault's allowed set, or too many requested. |
| `MARKET_UNAVAILABLE` | 409 | An allowed market has no usable cached row. |
| `MARKET_STALE` | 409 | An allowed market's cached data is past its freshness bound. |
| `IDEMPOTENCY_CONFLICT` | 409 | Same key reused with a **different** body. |
| `IDEMPOTENCY_REPLAY` | 409 | Same key and body already recorded (no double effect). |
| `READINESS_RESTRICTED` | 409 | Readiness unavailable for this runtime, run, or environment. |
| `RISK_REJECTED` | 422 | A trade intent was rejected by the risk engine; `details.rejection_code` carries one of the 21 stable risk codes and the intent is durably `rejected`. |
| `EXECUTION_FAILED` | 502 | Risk approved but the paper adapter failed; the intent is stamped `failed` and no half-written order/fill/position survives. |
| `EXECUTION_DISABLED` | — | Published for clients; the accepted terminal outcome of a paper trade intent in the paper-only flow (see [`quickstart.md`](quickstart.md)). |

### Investor accounting (Phase 4)

| Code | Meaning |
| --- | --- |
| `NAV_UNAVAILABLE` | Required NAV marks are missing/stale (e.g. admin recalculate refuses). |
| `INSUFFICIENT_BALANCE` | Not enough balance for the operation. |
| `INSUFFICIENT_SHARES` | Not enough vault shares for the operation. |
| `CAPACITY_EXCEEDED` | Vault capacity would be exceeded. |
| `DEPOSITS_DISABLED` | Deposits are gated off (vault or global flag). |
| `WITHDRAWALS_DISABLED` | Withdrawals are gated off (vault or global flag). |
| `PAPER_TRADING_DISABLED` | Paper trading is gated off (emergency flag). |
| `VAULT_INSOLVENT` | The vault cannot satisfy the operation. |
| `QUOTE_TOLERANCE_EXCEEDED` | A quoted price moved beyond tolerance. |
| `FEE_LOCKED` | Fee terms are locked and cannot change. |
| `ACCOUNTING_MISMATCH` | An accounting invariant check failed. |

### Public marketplace (Phase 5A) & admin (WS2)

| Code | Meaning |
| --- | --- |
| `CURSOR_INVALID` | Malformed public pagination cursor, or one minted for a different `sort` (422). |
| `AGENT_NOT_FOUND` | The referenced agent does not exist or is ineligible. |
| `DEVELOPER_NOT_FOUND` | The referenced developer does not exist. |
| `MARKET_DISABLED` | An admin-disabled market rejects new `open`/`increase` intents (`reduce`/`close` still flow); see [`admin-controls.md`](admin-controls.md#8a-market-disable). |

Risk rejection codes carried in `RISK_REJECTED.details.rejection_code` (the 21
stable values in `app/v1/risk/codes.py`) are enumerated in
[`runtime-protocol.md`](runtime-protocol.md#risk-rules-and-rejection-codes).

## Idempotency

Every V1 state-changing operation requires an `Idempotency-Key` header:

- **Wallet-authenticated management** endpoints: 8–128 characters.
- **Runtime write** endpoints (`decisions`, `logs`, `trade-intents`,
  `readiness-runs`, `.../finalize`): 8–200 characters matching
  `^[A-Za-z0-9._:-]+$`. A key containing secret-shaped data is
  `422 VALIDATION_ERROR`.
- **`POST /v1/runtime/heartbeat`** is naturally repeatable and takes **no** key.

Semantics an SDK must handle:

- **Replay (same key, same body):** returns the identical original response and
  produces **no** second effect. On credential/runtime-write paths this surfaces
  as `409 IDEMPOTENCY_REPLAY`; a replayed trade-intent short-circuits before any
  work and yields the same outcome as the first submission.
- **Conflict (same key, different body):** `409 IDEMPOTENCY_CONFLICT`. Do not
  reuse a key across semantically different requests.
- **Revoke** requires the header for interface uniformity but does not replay on
  it — revoking an already-revoked key is inherently safe and returns it
  unchanged. Omitting the header on revoke is still a request-validation failure.
- **Log batches** deduplicate on `batch_id` rather than full-response replay.

Generate a fresh key per logical operation (e.g. a UUID) and reuse it only to
safely retry that same operation after a network failure.

## Rate limiting

Runtime authentication charges **two** limiters
([`runtime-protocol.md`](runtime-protocol.md#rate-limiting-and-bounds)):

- **Coarse per-IP:** 600 requests / 60 s, charged **before** credential lookup —
  so `RATE_LIMITED` can arrive without a valid credential, and its timing may
  reflect other traffic from the same source address.
- **Per-credential:** 120 requests / 60 s, after the credential resolves.

Both return `429 RATE_LIMITED` in an **envelope**. Separately, the process-level
`mutation_rate_limit` middleware caps **any** `/v1/*` mutation and returns
`429 {"detail": "mutation rate limit exceeded"}` with **no** code. An SDK should
back off on any 429 and must not assume the body carries `RATE_LIMITED`.
