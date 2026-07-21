# OpenAPI Generation Report

## Result

- Specification: `openapi.yaml`
- OpenAPI version: 3.1.0
- Paths discovered: 54
- Operations discovered: 57
- Referenced schemas retained: 83
- Remaining TODO items: None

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
- Agent Launchpad files and routes from `feat/agent-launchpad` were excluded because they are not present or registered on `main`.

## Assumptions and decisions

- `https://purp-api-production.up.railway.app` is included because it is pinned as `NEXT_PUBLIC_API_BASE_URL` in `apps/web/.env.production`; localhost port 8000 comes from `apps/api/start.py` and the README.
- API title and version use the requested replaceable placeholders even though FastAPI currently declares `purp.win API` version `0.1.0`.
- Registered admin routes remain in the document even when deployment settings can make them return 503; that conditional response is documented.
- Dynamic maps such as per-venue status, table-size maps, evidence calculations, and normalized provider content remain JSON objects where the implementation intentionally permits provider-specific keys.
- Successful creation and mutation status codes remain 200 because that is what the route decorators currently emit.

## Validation

- YAML serialization and parse: passed with PyYAML 6.0.3.
- All local `$ref` targets: resolved.
- Path-template parameters: matched to required path parameters.
- `operationId` presence and uniqueness: passed for all 57 operations.
- Security scheme references: resolved and matched to the implemented header mechanisms.
- Unused schemas and reusable responses: removed by reference reachability before serialization.
- External OpenAPI lint: Redocly CLI recommended ruleset passed. Nine non-blocking warnings remain: the requested placeholder info has no license metadata, the required localhost server triggers the generic non-local-server rule, and seven genuinely public/read-only operations have no source-supported 4xx response to document.
