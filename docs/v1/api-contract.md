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

## Public marketplace surface

Phase 5A (A1–A7) added the unauthenticated public marketplace surface: no wallet session, no runtime key, no `Idempotency-Key`. Every route lives on `app/v1/public_routes.py::public_router`, and the eligibility rule below is enforced identically by every endpoint that reads a single agent or the catalog as a whole.

**Eligibility ("public"/listed):** an agent (and its vault) appears on this surface iff `StrategyAgent.status != "archived"`, `StrategyAgent.published_at IS NOT NULL`, and `StrategyAgent.visibility == "public"`. `/v1/explore/agents` also requires the agent to carry a `VaultMarketplaceMetrics` row (written by the precompute job); the agent-detail/sub-resource routes require a linked vault (`StrategyAgent.vault_id IS NOT NULL`). A private, unpublished, archived, vault-less, or nonexistent agent id is indistinguishable: every one of them 404s the same way.

### Endpoints

| Method | Path | Query/path params |
| --- | --- | --- |
| GET | `/v1/explore/agents` | `sort` (`trending`\|`risk_adjusted`\|`return_7d`\|`return_30d`\|`aum`\|`drawdown`\|`newest`, default `trending`), `mode` (`paper`\|`shadow`\|`live`), `market`, `strategy`, `min_track_days` (int ≥0), `max_drawdown` (decimal string), `deposits_open` (bool), `q` (name/ticker prefix, ≤120 chars), `limit` (1–100, default 24), `cursor` |
| GET | `/v1/explore/stats` | none |
| GET | `/v1/public/agents/{agent_id}` | path: `agent_id` |
| GET | `/v1/public/agents/{agent_id}/positions` | path: `agent_id`; `limit` (1–100, default 25), `cursor` |
| GET | `/v1/public/agents/{agent_id}/trades` | path: `agent_id`; `limit` (1–100, default 25), `cursor` |
| GET | `/v1/public/agents/{agent_id}/decisions` | path: `agent_id`; `limit` (1–100, default 25), `cursor` |
| GET | `/v1/public/agents/{agent_id}/versions` | path: `agent_id`; `limit` (1–100, default 25), `cursor` |
| GET | `/v1/public/vaults/{vault_id}/performance-series` | path: `vault_id`; `range` (`7d`\|`30d`\|`90d`\|`all`, default `30d`), `interval` (`hour`\|`day`, default `day`; forced to `day` whenever `hour` would exceed the 400-point cap) |
| GET | `/v1/developers` | `limit` (1–100, default 24), `cursor` |
| GET | `/v1/developers/{developer_id}` | path: `developer_id` (a `User.id`) |

Every list route defaults to page size 24 and caps `limit` at 100 (`422` above that) — there is no unpaginated public list.

### Response projections (field names)

- **`ExplorePageOut`**: `items: ExploreAgentCardOut[]`, `next_cursor`, `as_of`. Each `ExploreAgentCardOut`: `agent_id`, `vault_id`, `name`, `slug`, `ticker`, `avatar_url`, `developer` (`ExploreDeveloperOut`: `id`, `display_name`), `mode`, `runtime_status` (`online`\|`stale`\|`offline`\|`none`), `return_7d`, `return_30d`, `max_drawdown`, `aum`, `share_price`, `vault_age_seconds`, `strategy_category`, `capacity`, `capacity_remaining`, `performance_fee_bps`, `deposits_open`, `nav_status` (`complete`\|`unavailable`), `sparkline` (≤32 daily closes, decimal strings).
- **`ExploreStatsOut`**: `agent_count`, `total_paper_aum`, `investor_count`, `trades_24h`, `unpriced_vault_count`, `as_of`.
- **`PublicAgentDetailOut`**: `agent` (`PublicAgentRefOut`: `id`, `name`, `slug`, `ticker`, `avatar_url`, `description`, `strategy_category`, `created_at`), `developer` (`PublicDeveloperRefOut`: `id`, `display_name`), `mode`, `runtime_status`, `vault` (`PublicVaultOut`: `id`, `name`, `mode`, `status`, `share_price`, `net_asset_value`, `capacity`, `minimum_deposit`, `maximum_deposit_per_user`, `performance_fee_bps`, `protocol_fee_share_bps`, `deposits_enabled`, `withdrawals_enabled`, `vault_age_seconds`, `created_at`), `performance` (`VaultPerformanceOut`, null when unavailable), `risk` (`PublicRiskSummaryOut`), `investor_count`, `capacity_remaining`, `data_freshness` (`PublicDataFreshnessOut`: `latest_nav_at`, `nav_status`), `close_only`, `risk_state`.
- **`PublicPositionPageOut`**: `items: PublicPositionOut[]` (`market`, `side`, `size`, `entry_price`, `mark_price`, `unrealized_pnl`, `leverage`, `liquidation_distance_pct`), `next_cursor`.
- **`PublicTradePageOut`**: `items: PublicTradeOut[]` (`market`, `side`, `size`, `price`, `fee`, `executed_at`), `next_cursor`.
- **`PublicDecisionPageOut`**: `items: PublicDecisionOut[]` (`id`, `created_at`, `source`, `summary`, `evidence[]`, `confidence`, `intent` (`market`, `side`, `notional`), `risk_outcome`, `rejection_reason_code`, `outcome_pnl`), `next_cursor`.
- **`PublicVersionPageOut`**: `items: PublicVersionOut[]` (`version`, `activated_at`, `changelog`), `next_cursor`.
- **`NavSeriesOut`**: `vault_id`, `interval` (`raw`\|`hour`\|`day`), `points: NavPointOut[]` (`timestamp`, `share_price`, `net_assets`, `status`: `complete`\|`unavailable`). A bucket with no recorded snapshot is an explicit `status="unavailable"` gap point — never interpolated.
- **`DeveloperPageOut`**: `items: DeveloperCardOut[]` (`id`, `display_name`, `agent_count`, `active_agent_count`, `combined_paper_aum`, `track_record_seconds`, `simulated_fees_earned`), `next_cursor`.
- **`DeveloperProfileOut`**: the `DeveloperCardOut` fields plus `agents: ExploreAgentCardOut[]` (active public agents) and `archived_agents: DeveloperArchivedAgentOut[]` (`id`, `name`, `ticker`, `archived_at`); `repository_url` is always `null` (no such field exists on any user/agent record today, kept rather than omitted).

All financial fields above are fixed-precision decimal strings, never floats or bare numbers; an unavailable NAV/AUM/`combined_paper_aum` is `null`, never `0`.

### Cursor format

Every `cursor` value across this surface is an opaque base64url token minted by `app/v1/public_cursor.py` (not signed or encrypted — there is no cryptographic integrity check). **Do not parse it** — treat it strictly as an opaque continuation token. A structurally invalid cursor (bad base64url, bad JSON, wrong shape) or one minted for a different `sort` than the request specifies is rejected with `422 CURSOR_INVALID`. A well-formed cursor with an altered value is not rejected: it simply repositions the keyset scan within the same already-public data, so this has no security impact.

### Cache headers

Every `public_router` GET carries, via the `public_cache_headers()` dependency wired at router construction (`app/v1/public_cache.py`):

```text
Cache-Control: public, max-age=30, stale-while-revalidate=60
Vary: Accept-Encoding
```

This is router-level (new routes inherit it automatically) and applies only to 200 responses: a public 404 (e.g. a nonexistent/ineligible `agent_id`) is **not** cached, because the registered `V1Error` exception handler builds a fresh `JSONResponse` that never inherits the dependency-set header. The authenticated `/v1/portfolio` (a different router) keeps its own unrelated `private, no-store` header, untouched by this mechanism.

### `agent_reported` reasoning label

`GET /v1/public/agents/{agent_id}/decisions` returns each item's `source` field pinned to the literal `"agent_reported"` (`PublicDecisionOut.source: Literal["agent_reported"] = "agent_reported"`). This marks every decision as the agent's own self-reported claim (summary/evidence/confidence) — never something the risk engine independently verified. `risk_outcome`/`rejection_reason_code` are populated only when the decision is linked to an actual `RiskDecision` row; `outcome_pnl` is always `null` today (no linkage from a runtime decision to realized P&L exists yet).

### Keyset-drift contract (concurrent writes during pagination)

Both `/v1/explore/agents` (ranked over precomputed `VaultMarketplaceMetrics`, refreshed periodically by the accounting cycle) and `/v1/developers` (ranked over a live-recomputed `combined_paper_aum` aggregate, re-derived from current `VaultMarketplaceMetrics` on every request) use keyset (cursor) pagination: the cursor encodes only `(sort value, id)` from the last row of the previous page, not a frozen snapshot ordering. Per `developers_endpoint`'s documented behavior (`app/v1/public_routes.py`, `/v1/developers`):

- **Guaranteed, always:** a well-formed `200` page, never an error from a stale cursor value; no duplicate item *within* a single page.
- **Guaranteed, per single request:** a deterministic total order (`combined_paper_aum`/ranked metric desc, NULLs last, `id` desc as tiebreak), applied fresh on every call.
- **Not guaranteed across two separate page fetches whose underlying values drifted in between:** an item can be skipped (its old rank position no longer satisfies the stale cursor predicate) or, less commonly, re-shown. This is accepted, not solved with a snapshot/materialized ordering — see `test_pagination_drift_when_aum_changes_between_page_fetches` in `app/tests/test_v1_public_developers.py`.

### Privacy

No public route on this surface returns `owner_address`/`owner_wallet_address`, any investor account/share-balance data, API-key metadata, or idempotency internals. The only owner-identifying field anywhere is the public developer identity (`{id, display_name}`, from `ExploreDeveloperOut`/`PublicDeveloperRefOut`/`DeveloperCardOut`): `display_name` is the developer's chosen name if set, else a truncated wallet address (`0xa1a1…a1a1` style) computed by the shared `_developer_identity` helper so the fallback can never drift between endpoints.

## Credential and trust semantics

- Wallet/admin authentication and runtime-key authentication are separate systems. A wallet session is rejected by `/v1/runtime/*`, a runtime key is rejected by management and admin endpoints, and neither principal substitutes for the other.
- Wallet sessions are opaque bearer tokens whose hashes are stored in PostgreSQL.
- Runtime keys have the fixed syntax `purp_(test|live)_<11 base64url chars>_<43 base64url chars>`. They are shown once, stored as an HMAC-SHA-256 digest under a versioned pepper plus prefix/scopes/environment, have immutable scopes, and are permanently bound to one deployment.
- Runtime keys cannot request custody, withdrawals, transfers, risk administration, or key administration.
- Agent reasoning, confidence, evidence, network messages, and runtime messages are untrusted claims even when authenticated.
- SSE continues to use one-minute, single-use, agent-scoped tickets; wallet bearer tokens and runtime keys never appear in EventSource URLs.
