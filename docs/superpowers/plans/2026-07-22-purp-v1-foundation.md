# Purp V1 Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish the audited, versioned, fixed-precision, paper-only database and API contract foundation for Purp V1 while preserving the existing launchpad and marketplace.

**Architecture:** Selectively integrate the existing launchpad backend/Alembic history, then add a focused `app/v1` domain package that shares the existing SQLModel engine and principal system. Existing routes remain compatibility adapters; new contracts are generated deterministically from FastAPI and consumed by `purp-app` as generated TypeScript.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic 2, SQLModel/SQLAlchemy, Alembic, PostgreSQL (authoritative), SQLite (tests), pytest, Next.js 14 static export, TypeScript, openapi-typescript.

## Global Constraints

- Keep `purp-app` TypeScript, Next.js, and static export.
- Keep FastAPI for V1 and mount all new endpoints below `/v1/`; runtime endpoints below `/v1/runtime/`.
- PostgreSQL is authoritative; Redis is never the financial ledger.
- All new money, price, quantity, share, NAV, and fee columns use fixed-precision decimals.
- FastAPI OpenAPI is the contract source of truth; no handwritten V1 response interfaces.
- Preserve paper, shadow, and restricted-live distinctions; public and restricted live default disabled.
- Agent credentials never carry withdrawal, transfer, custody, risk-administration, or key-administration scopes.
- Completed money-like ledger rows are append-only; corrections are compensating entries.
- State-changing endpoints require idempotency keys.
- Do not implement paper execution, deposits, withdrawals, or fee settlement in Phase 1.

---

### Task 1: Restore the existing launchpad backend baseline

**Files:**
- Integrate from `feat/agent-launchpad`: `apps/api/alembic/**`, `apps/api/app/api/routes_launchpad.py`, launchpad models/schemas/services/tests, worker and Railway worker configuration.
- Exclude: `apps/app/**` and launchpad copies in `apps/web/**`.
- Preserve: root `openapi.yaml` until the deterministic replacement is generated.

**Interfaces:**
- Produces: working `/launchpad/*` compatibility routes and `app.database.migrate()`.
- Consumes: existing wallet principal and SQLModel engine.

- [ ] Run the launchpad branch test suite before Phase 1 edits and record the result.
- [ ] Integrate only backend, migration, worker, and environment changes.
- [ ] Run `python -m pytest -q`; expected: launchpad and original suites pass.

### Task 2: Add V1 terminology and state machines with TDD

**Files:**
- Create: `apps/api/app/v1/domain.py`
- Test: `apps/api/app/tests/test_v1_domain.py`
- Create: `docs/v1/domain-model.md`

**Interfaces:**
- Produces: explicit `StrEnum` values and `validate_transition(domain, current, target)`.
- Consumes: no persistence.

- [ ] Write failing parameterized tests for all allowed and rejected Agent, Deployment, Vault, Trade Intent, Order, Deposit, and Withdrawal transitions.
- [ ] Run `python -m pytest app/tests/test_v1_domain.py -q`; expected: import failure.
- [ ] Implement enums and transition maps; raise `InvalidStateTransition` for any absent edge.
- [ ] Re-run the focused tests; expected: pass.

### Task 3: Add feature flags and backend enforcement with TDD

**Files:**
- Modify: `apps/api/app/config.py`
- Create: `apps/api/app/v1/feature_flags.py`
- Create: `apps/api/app/v1/dependencies.py`
- Test: `apps/api/app/tests/test_v1_feature_flags.py`
- Create: `docs/v1/feature-flags.md`
- Modify: `.env.example`

**Interfaces:**
- Produces: `FeatureFlag`, `FeatureContext`, `is_feature_enabled()`, and `require_feature()`.
- Consumes: environment defaults plus optional user/agent allowlist JSON.

- [ ] Write failing tests for enabled defaults, disabled behavior, user allowlists, agent allowlists, and both live flags defaulting false.
- [ ] Implement typed settings and resolution precedence.
- [ ] Apply dependencies to V1 mutations and compatibility launchpad creation/deployment paths.
- [ ] Re-run focused and launchpad route tests.

### Task 4: Add fixed-precision V1 models, constraints, and migration with TDD

**Files:**
- Create: `apps/api/app/v1/models.py`
- Modify: `apps/api/app/models.py` to register V1 metadata and compatibility aliases.
- Create: `apps/api/alembic/versions/20260722_1000_v1_foundation.py`
- Test: `apps/api/app/tests/test_v1_models.py`
- Test: `apps/api/app/tests/test_v1_migration.py`
- Create: `docs/v1/database.md`

**Interfaces:**
- Produces: `User`, `AgentVersion`, `Runtime`, `AgentApiKey`, `Vault`, `VaultRiskLimits`, `VaultAccount`, `VaultTransaction`, `TradeIntent`, `RiskDecision`, `Order`, `Fill`, `Position`, `NavSnapshot`, `FeeAccrual`, V1 `AgentDecision`, `RuntimeEvent`, and expanded `AuditEvent`/agent/deployment records.
- Consumes: existing `strategy_agents`, `agent_deployments`, and SQLModel metadata.

- [ ] Write failing metadata tests asserting `Numeric` for every financial field, required unique/check constraints, indexes, and absence of a plaintext API-key column.
- [ ] Implement the minimum model declarations to satisfy metadata tests.
- [ ] Write a reversible Alembic migration matching the model metadata.
- [ ] Upgrade an empty SQLite database to head, downgrade one revision, and upgrade again.
- [ ] Run existing migration-doctor tests and all focused model/migration tests.

### Task 5: Add audit, immutable versions, API keys, and foundation services with TDD

**Files:**
- Create: `apps/api/app/v1/audit.py`
- Create: `apps/api/app/v1/services.py`
- Test: `apps/api/app/tests/test_v1_services.py`

**Interfaces:**
- Produces: `record_audit_event()`, idempotent agent/version/key/deployment/vault/risk/flag mutation functions, API-key `prefix.secret` issuance with SHA-256 hash persistence, and activated-version immutability.
- Consumes: V1 models, transition validation, `Principal`, and a SQLModel `Session`.

- [ ] Write failing tests proving plaintext keys are returned once and never persisted, activated versions reject mutation, repeated idempotency keys return the original result, completed transactions reject mutation, and every required action writes an audit event.
- [ ] Implement minimal services and cryptographic hashing.
- [ ] Run focused tests and inspect stored rows directly.

### Task 6: Add `/v1` and `/v1/runtime` foundation contracts with TDD

**Files:**
- Create: `apps/api/app/v1/schemas.py`
- Create: `apps/api/app/v1/routes.py`
- Create: `apps/api/app/v1/runtime_routes.py`
- Modify: `apps/api/app/main.py`
- Test: `apps/api/app/tests/test_v1_routes.py`

**Interfaces:**
- Produces: paper-only CRUD/foundation endpoints, string-serialized decimals, explicit enums, runtime tags, admin tags, and feature-flag enforcement.
- Consumes: V1 services and existing wallet authentication.

- [ ] Write failing route tests for version prefixes, idempotency headers, decimal strings, flags, ownership, invalid transitions, runtime scopes, and paper-only descriptions.
- [ ] Implement schemas and routers. Do not add deposit/withdrawal/order execution handlers.
- [ ] Preserve legacy routes and add adapter notes/deprecation metadata only where accurate.
- [ ] Run V1 and legacy route tests.

### Task 7: Make OpenAPI deterministic and generate frontend contracts

**Files:**
- Create: `scripts/export_openapi.py`
- Create: `openapi/openapi.json`
- Create: `.github/workflows/contracts.yml`
- Test: `apps/api/app/tests/test_openapi_contract.py`
- Modify: `purp-app/package.json`, `purp-app/package-lock.json`
- Create: `purp-app/scripts/generate-api.mjs`
- Create: `purp-app/openapi/openapi.json`
- Create: `purp-app/lib/generated/api-schema.d.ts`
- Create: `purp-app/.github/workflows/contracts.yml`
- Create: `docs/v1/api-contract.md`

**Interfaces:**
- Produces: `python scripts/export_openapi.py [--check]`, `npm run api:generate`, and `npm run api:check`.
- Consumes: `app.main:app.openapi()` and the checked-in backend artifact.

- [ ] Write a failing test that exports twice and asserts byte equality, explicit V1 enums/tags, no secret examples, and string financial fields.
- [ ] Implement sorted JSON export with a trailing newline and check mode.
- [ ] Pin `openapi-typescript`, generate the TypeScript declaration with a do-not-edit banner, and compare bytes in check mode.
- [ ] Add backend and frontend CI workflows that fail on drift.
- [ ] Ensure handwritten request behavior remains unchanged and no V1 interface is added to `lib/types.ts`.

### Task 8: Documentation, SDK repository boundary, and full verification

**Files:**
- Modify: `README.md`, `purp-app/README.md`
- Create if absent: `purp-agent-kit/README.md`, `purp-agent-kit/.gitignore`
- Verify required `docs/v1/*.md` files.

**Interfaces:**
- Produces: documented commands, environment variables, migration ownership, compatibility map, and SDK boundary.

- [ ] Run `python -m pytest -q` in `purp/apps/api`.
- [ ] Run Alembic upgrade/downgrade/upgrade against a temporary database.
- [ ] Run `python scripts/export_openapi.py --check` in `purp`.
- [ ] Run `npm run api:check`, `npm run lint`, and `npm run build` in `purp-app`.
- [ ] Search generated static assets for `localhost:8000`; expected: no match.
- [ ] Review `git diff --check`, repository statuses, every changed file, migration list, and compatibility notes before claiming completion.
