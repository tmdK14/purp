# Purp V1 Architecture Audit

Date: 2026-07-22

## Executive decision

Purp V1 will extend the existing FastAPI and SQLModel application. PostgreSQL is the production system of record, Alembic owns schema changes, and the FastAPI-generated OpenAPI document owns all new HTTP contracts. The existing Agent Launchpad implementation on `feat/agent-launchpad` is the compatibility baseline: its `/launchpad/*` routes remain available while new foundation endpoints are introduced below `/v1/*` and runtime endpoints below `/v1/runtime/*`.

The existing `PaperVault` is not an investor vault. It records one coin/cohort paper strategy and its forward performance. V1 therefore adds a separate pooled `Vault` domain with shares, transactions, risk limits, NAV snapshots, positions, orders, and fills. This avoids silently changing the meaning of deployed marketplace data.

## Current architecture

| Area | Current implementation | Finding |
| --- | --- | --- |
| API | FastAPI, routers mounted directly without a global version prefix | Reuse; add `/v1` routers without renaming production routes. |
| Persistence | SQLModel/SQLAlchemy; SQLite local default and PostgreSQL on Railway | Reuse the ORM/session pattern. PostgreSQL is authoritative for V1. |
| Migrations | `main` uses `create_all` plus an additive-column shim; `feat/agent-launchpad` introduces Alembic adoption, upgrade, downgrade, and migration-doctor logic | Adopt the launchpad Alembic path and freeze the old shim. |
| Authentication | EIP-191 wallet nonce verification; opaque bearer sessions are stored only as hashes; optional admin header | Reuse wallet principals and scopes. Add a stable user identity record keyed by normalized wallet address. |
| Agent creation | Complete `/launchpad/*` implementation exists on `feat/agent-launchpad`; current `main` only documents it in `openapi.yaml` | Integrate the backend implementation and preserve its routes as adapters. |
| Agent runtime | Dedicated agent worker, atomic PostgreSQL claims, paper/shadow/live concepts, decisions, positions, metrics, alerts, and reconciliation | Reuse. Keep the worker separate from the API process in production. |
| SSE | Authenticated request mints a one-minute, single-use, agent-scoped ticket; EventSource consumes the ticket | Reuse unchanged; never put session bearer tokens in URLs. |
| Market data | Venue adapters normalize snapshots; scoring and read caches serve market/routing APIs | Reuse for later paper execution and risk snapshots; Phase 1 creates no execution behavior. |
| Legacy vaults | `PaperVault`, `PaperVaultSnapshot`, `StrategyListing`, and wallet-cohort services produce public paper track records | Preserve as the strategy-performance source until an explicit migration maps listings to V1 vaults. |
| Existing execution | `ExecutionIntent`/`ExecutionFill` and guarded trading accounts support default-off venue execution | Preserve. V1 trade intents/orders/fills are platform-vault records and do not grant agent custody permissions. |
| Jobs/cache | In-process caches and asyncio loops; separate launchpad worker; no Redis dependency | Retain. Redis is optional and never authoritative. |
| Frontend | `purp-app` is Next.js 14, TypeScript, static export, with timeout/retry-safe handwritten helpers and duplicated handwritten response types | Preserve request behavior; generate new types from OpenAPI and let wrappers consume generated types. |
| CI | No tracked repository CI workflows | Add deterministic backend contract checks and frontend generated-client drift checks. |

Baseline verification before Phase 1 changes:

- Backend: `222 passed` with `python -m pytest -q`.
- `purp-app`: `npm run build` completed a 10-page static export.
- `purp-app` had user-owned uncommitted UI changes before Phase 1; Phase 1 must not overwrite them.

## Reusable systems

- FastAPI app lifecycle, middleware, CORS, error envelopes, and router structure.
- SQLModel engine/session dependency and the launchpad branch's Alembic adoption logic.
- Wallet authentication, token hashing, principal/scopes, and address normalization.
- Launchpad agent composition, sources, route generation/testing, deployments, worker, SSE, decisions, evidence, activity, alerts, and agent-network trust labeling.
- Existing idempotency indexes on launchpad deployments/runs/messages and execution intents.
- Existing audit-event writes in authentication and execution paths.
- Static-export frontend architecture and its hard request timeout, GET-only retry, and non-GET no-retry behavior.
- Marketplace paper-vault performance calculations and public strategy cards, as a legacy read model rather than the V1 financial ledger.

## Missing systems

- A stable V1 user/developer record and an agent record carrying publication, visibility, version, and vault ownership.
- Immutable activated agent versions and explicit state-transition validation.
- Runtime registrations and hashed, scoped agent API keys.
- Investor vaults, risk limits, accounts, append-only transactions, trade intents, risk decisions, orders, fills, positions, NAV snapshots, high-water marks, and fee accrual records.
- Fixed-precision database columns for all new money, price, quantity, share, NAV, and fee values.
- Database-backed feature-flag overrides plus environment defaults and user/agent allowlists.
- A centralized audit helper that captures before/after JSON and request metadata.
- Deterministic OpenAPI export, generated frontend contracts, and contract-drift CI.
- `/v1/*` and `/v1/runtime/*` versioned foundation endpoints.

## Conflicting systems

| Conflict | Resolution |
| --- | --- |
| `StrategyAgent` is the launchpad agent but lacks V1 publication/version/vault fields | Adapt the existing table with additive V1 fields and expose `Agent` terminology at the V1 API. Keep the legacy Python name as a compatibility alias where needed. |
| `AgentProfileVersion`/`AgentRouteVersion` are composition artifacts, not immutable deployable agent versions | Preserve them and add `AgentVersion` as the immutable deployment contract. A V1 version may reference source/config metadata without rewriting route history. |
| Existing `AgentDeployment` uses launchpad runtime states and legacy equity floats | Add V1 runtime/version/environment/heartbeat fields and map legacy terminal names through an adapter. New ledger values live in fixed-precision V1 tables. |
| Existing `PaperVault` sounds like the requested vault but represents a coin/cohort strategy | Keep it as `LegacyPaperVault` in domain documentation and add the V1 pooled `Vault` table. Do not attach investor balances to the legacy table. |
| Existing `ExecutionIntent` is a venue-account control-plane request | Keep it for guarded execution. V1 `TradeIntent` belongs to an agent deployment and vault and passes the platform risk engine before any order exists. |
| Existing root `openapi.yaml` combines code from two branches and is not reproducibly generated from the checked-out app | Replace the contract workflow with a deterministic export from `app.openapi()`. Keep any historical document only as non-authoritative reference. |
| Frontend `lib/types.ts` manually duplicates launchpad responses | Do not add V1 contracts there. Generate `lib/generated/*`; existing helpers may wrap generated operations while legacy types migrate gradually. |

## Proposed migration path

1. Integrate the existing launchpad backend and Alembic history without copying the old agent frontend back into `purp`.
2. Freeze the pre-Alembic schema shim and run the launchpad migration-adoption tests.
3. Add V1 enums, state transitions, feature flags, audit service, and fixed-precision SQLModel tables.
4. Add one reversible Alembic revision that creates V1 tables, constraints, and indexes and additively extends the launchpad agent/deployment tables.
5. Add paper-only V1 foundation endpoints. No deposit execution, withdrawal execution, order execution, or fee settlement is implemented in Phase 1.
6. Export a deterministic OpenAPI document and generate frontend TypeScript contracts from it.
7. Preserve `/launchpad/*`, `/agent/*`, `/paper-vaults`, `/marketplace/*`, and existing execution routes. Document their ownership and migration status.
8. Migrate frontend wrappers endpoint-by-endpoint in later phases; no wholesale UI rewrite is required for Phase 1.

## Domain ownership

| Domain | Authoritative owner | Notes |
| --- | --- | --- |
| Identity/authentication | FastAPI + PostgreSQL | Wallet address is an authentication method; user ID is the internal owner key. |
| Agent identity/publication | V1 agent record in PostgreSQL | Existing launchpad composition writes through a compatibility adapter. |
| Agent composition | Launchpad profile/route/source records | Preserved as authoring history. |
| Deployable code/config | V1 agent version | Activated rows are immutable. |
| Runtime registration/API keys | V1 runtime and API-key records | Only hashes/prefixes persist; scopes exclude custody/admin powers. |
| Deployment scheduling | Launchpad worker + V1-extended deployment record | PostgreSQL claims are authoritative; Redis may only assist locks/jobs later. |
| Market data | Existing normalized market tables/services | Inputs to later paper execution and risk evaluation. |
| Investor vault accounting | V1 vault ledger tables | Vault transaction rows are append-only after completion; account rows are projections. |
| Trade/risk/order lifecycle | V1 intent, risk decision, order, fill, and position tables | No paper execution is performed in Phase 1. |
| Public legacy strategy performance | Existing paper-vault/marketplace read model | Kept until an explicit data migration is designed. |
| Contracts | FastAPI-generated OpenAPI document | Generated TypeScript is downstream; handwritten wrappers are not the schema source. |
| Feature flags | Backend environment defaults + PostgreSQL overrides/allowlists | Backend enforcement is mandatory. |
| Audit | Append-only PostgreSQL audit events | Agent-authored reasoning remains an untrusted claim, not an audit fact. |

## Repository responsibilities

| Repository | Responsibility | Must not own |
| --- | --- | --- |
| `purp` | FastAPI, SQLModel/Alembic, risk/ledger foundations, OpenAPI source, workers, compatibility routes, backend tests | A second frontend contract definition or unrestricted real-money behavior. |
| `purp-app` | Static Next.js marketplace/agent UI, generated API types, safe request wrappers, static build | Handwritten V1 response interfaces, server-only secrets, or authoritative business rules. |
| `purp-agent-kit` | Runtime protocol/SDK packaging built from the same OpenAPI contract in a later phase | Ledger access, custody/admin scopes, or a second API schema. |

## Data flow

```mermaid
flowchart LR
    Dev["Developer wallet"] -->|"EIP-191 session"| API["FastAPI /v1"]
    Runtime["Custom agent runtime"] -->|"hashed scoped API key"| RuntimeAPI["/v1/runtime"]
    API --> Flags["Backend feature-flag resolver"]
    RuntimeAPI --> Flags
    API --> Domain["Agent, version, deployment, vault services"]
    RuntimeAPI --> Intent["Trade-intent intake (foundation only)"]
    Intent --> Risk["Platform-owned risk decision"]
    Risk -. "paper execution: later phase" .-> Orders["Orders and fills"]
    Domain --> DB[("PostgreSQL authoritative state")]
    Intent --> DB
    Risk --> DB
    Orders --> DB
    DB --> Ledger["Append-only transactions / fills / NAV snapshots"]
    Ledger --> Projection["Vault-account and position projections"]
    DB --> Audit["Append-only audit events"]
    Market["Existing normalized market data"] --> Risk
    API --> OpenAPI["Deterministic OpenAPI artifact"]
    OpenAPI --> Generated["Generated TypeScript contracts"]
    Generated --> SPA["purp-app static export"]
    Legacy["/launchpad and legacy marketplace routes"] --> Domain
```

## Risks and assumptions

- The launchpad implementation is complete but is not on `main`; selective integration is required to avoid reintroducing its duplicated `apps/app` frontend.
- Production already has pre-Alembic tables. The adoption/migration-doctor path must remain tested before V1 runs on PostgreSQL.
- SQLite remains useful for local tests but is not authoritative production storage. PostgreSQL-only concurrency behavior requires an integration environment before public launch.
- Legacy float columns remain in non-ledger market analytics and paper simulation history. New V1 financial/ledger columns use `NUMERIC`; converting all historical analytics is a separate migration with service-wide arithmetic impact.
- A completed ledger record must never be updated. Phase 1 enforces this in service code and database constraints where portable; production roles/triggers can add defense in depth later.
- Feature flags default public live and restricted live to false. Enabling a flag alone never grants a runtime custody, transfer, withdrawal, or administration scope.
- Deposits, withdrawals, fee settlement, and paper execution are modeled but deliberately have no execution endpoints in Phase 1.
- `purp-app` has pre-existing uncommitted visual changes. Contract work is isolated to package scripts, generated files, and documentation.
