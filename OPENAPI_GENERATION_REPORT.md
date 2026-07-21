# OpenAPI Generation Report

## Result

- Specification: `openapi.yaml`
- OpenAPI version: 3.1.0
- Paths discovered: 90
- Operations discovered: 101
- Referenced schemas retained: 114
- Remaining TODO items: None

### Scope: two branches in one document

The deployed API is `main` (57 operations). The Agent Launchpad API (44 operations)
is implemented on `feat/agent-launchpad`, is **not merged and not deployed**, and
production returns 404 for every `/launchpad/*` path — verified live:

```
GET https://purp-api-production.up.railway.app/health             -> 200
GET https://purp-api-production.up.railway.app/marketplace/strategies -> 200
GET https://purp-api-production.up.railway.app/launchpad/explore  -> 404
```

Both surfaces are documented in one file at the user's direction. The launchpad
operations carry the `Agent Launchpad` / `Agent Network` tags, an explicit warning
in every operation description, and a scope comment at the top of `openapi.yaml`.
They are additionally gated at runtime behind the `launchpad_enabled` setting,
which returns 404 `launchpad is not enabled` when off.

## Backend detected

- Language: Python
- Framework: FastAPI with Pydantic 2 and SQLModel
- Development server: Uvicorn on port 8000
- Entry points: `apps/api/start.py` loads `app.main:app`; the application and lifespan are defined in `apps/api/app/main.py`.
- Router mounting: routers are included directly on the application with their declared prefixes; there is no global `/api` or version prefix.

## Source analyzed

Router and handler files:

- `apps/api/app/main.py`
- `apps/api/app/api/routes_venues.py`
- `apps/api/app/api/routes_markets.py`
- `apps/api/app/api/routes_assets.py`
- `apps/api/app/api/routes_alerts.py`
- `apps/api/app/api/routes_agents.py`
- `apps/api/app/api/routes_auth.py`
- `apps/api/app/api/routes_wallets.py`
- `apps/api/app/api/routes_execution.py`
- `apps/api/app/api/routes_marketplace.py`
- `apps/api/app/api/routes_launchpad.py` (from `feat/agent-launchpad`, read via a
  detached git worktree so the `main` checkout was never modified)

Validation, model, authentication, serialization, and response-shaping files:

- `apps/api/app/schemas.py`
- `apps/api/app/models.py`
- `apps/api/app/database.py`
- `apps/api/app/config.py`
- `apps/api/app/services/auth.py`
- Route-called service modules under `apps/api/app/services/`
- HTTP job implementations under `apps/api/app/jobs/`

FastAPI route decorators and generated Pydantic schemas were used as the structural baseline. Untyped dictionaries and directly returned SQLModel objects were traced into their handlers and service/model definitions and given concrete response schemas.

## Authentication and middleware

- Opaque wallet session: `Authorization: Bearer <token>`, issued by the EIP-191 `/auth/verify` flow. It is explicitly documented as opaque, not JWT.
- Shared admin API key: `X-Admin-Token`. Admin-only operations return 503 when no server token is configured.
- Protected principal routes accept either the opaque wallet session or the admin token. `account:read` and `account:trade` permission checks are recorded with `x-required-scope` and operation descriptions.
- Global mutation middleware: POST, PUT, PATCH, and DELETE requests are limited per client IP and path over a 60-second window and can return 429.
- CORS is configured globally but does not use credentialed cookies.

## Error behavior

The application has no custom centralized exception handler. The specification documents FastAPI/Pydantic 422 validation responses, explicit `HTTPException` responses, feature/admin disablement, upstream 502 responses, the Hyperliquid-only reconciliation endpoint's 501 response, and the mutation-rate-limit 429 envelope. Ownership checks intentionally use 404 for another user's resources.

## Endpoints skipped

- FastAPI's generated `/docs`, `/redoc`, and `/openapi.json` documentation infrastructure is not self-documented as business API operations.
- Next.js frontend routes in `apps/web` and `apps/app` were excluded.
- Tests, mocks, collectors' outbound exchange calls, background loops without HTTP decorators, CLI/worker entry points, research scripts, database migrations, and smart-contract methods were excluded because they do not register backend HTTP operations.
- No endpoint was skipped. The Agent Launchpad router was included from
  `feat/agent-launchpad` and flagged as unreleased rather than omitted.

## Assumptions and decisions

- `https://purp-api-production.up.railway.app` is included because it is pinned as `NEXT_PUBLIC_API_BASE_URL` in `apps/web/.env.production`; localhost port 8000 comes from `apps/api/start.py` and the README.
- API title and version use the requested replaceable placeholders even though FastAPI currently declares `purp.win API` version `0.1.0`.
- Registered admin routes remain in the document even when deployment settings can make them return 503; that conditional response is documented.
- Dynamic maps such as per-venue status, table-size maps, evidence calculations, and normalized provider content remain JSON objects where the implementation intentionally permits provider-specific keys.
- Successful creation and mutation status codes remain 200 because that is what the route decorators currently emit.
- Launchpad operations were derived from FastAPI's own generated schema (`app.openapi()`
  executed against the branch), not hand-transcribed, so parameters and response models
  come directly from the route signatures and Pydantic models.
- Launchpad security was assigned per operation by parsing which handlers depend on
  `require_principal`: 42 of 44 require a session or admin token; `GET /launchpad/explore`
  is public and `GET /launchpad/agents/{agent_id}/stream` authenticates with a single-use
  `ticket` query parameter instead, so both carry `security: []`.
- FastAPI emitted `authorization` and `x-admin-token` as explicit header parameters on
  guarded launchpad routes. All 84 were removed: they duplicate the declared security
  schemes, and the hand-curated `main` operations do not carry them either.

## Validation

- YAML serialization and parse: passed with PyYAML 6.0.3.
- All local `$ref` targets: resolved.
- Path-template parameters: matched to required path parameters.
- `operationId` presence and uniqueness: passed for all 101 operations.
- Redocly CLI lint: **valid**, 9 warnings, all stylistic and pre-existing — one
  `no-server-example.com`-class note on the required localhost server, and eight
  `operation-4xx-response` notes on parameterless endpoints (`/venues`, `/markets/regime`,
  `/agent/capabilities`, `/paper-vaults`, `/health`, `/health/venues`,
  `/jobs/collect/status`) that genuinely have no client-error path. Padding them with
  invented 4XX responses would violate the accuracy rules, so they were left alone.
- Merging the 44 launchpad operations introduced no new lint warnings.
- Unused components after merge: none. Name collisions between the branch schemas and
  the existing components: none (33 schemas pulled in, 2 already present and identical).
- Security scheme references: resolved and matched to the implemented header mechanisms.
- Unused schemas and reusable responses: removed by reference reachability before serialization.
- External OpenAPI lint: Redocly CLI recommended ruleset passed. Nine non-blocking warnings remain: the requested placeholder info has no license metadata, the required localhost server triggers the generic non-local-server rule, and seven genuinely public/read-only operations have no source-supported 4xx response to document.
