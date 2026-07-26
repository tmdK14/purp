# Phase 6 · WS6 — Smoke, Docs & Staging Seed (Design Specification)

- **Status:** DRAFT, self-approved under delegated autonomy (2026-07-26).
- **Base heads:** backend code `29ed5d2`→(WS5), frontend `5eb7925`, agent-kit `64e1703`. (WS6 starts from the WS5 freeze head.)
- **Scope stance:** LOCAL BUILD + VERIFY, NO DEPLOY. No push / merge / tag / publish. The design says "against staging/local"; the no-deploy boundary means everything is run **LOCALLY** against a loopback FastAPI on SQLite — staging execution is **UNVERIFIED**. Evidence discipline binding.

## 0. Scope (master design §3 WS6, steps 10–12; acceptance #9/#10)
Three deliverables (counts fixed by the master design; the concrete lists are enumerated here):
1. **Automated launch smoke-test script — 19 checks** — using safe test credentials against a local instance; runs green locally.
2. **Documentation set — 18 documents** — including a clean-env **quickstart** whose outcome is an agent **create → connect → heartbeat → paper-intent** with no undocumented steps; a `docs.purp.win` site scaffold (authored, not deployed).
3. **Staging seeder — 10 realistic, clearly-marked demo agents** — not all profitable; must include losing / high-drawdown / paused / disconnected / deposits-closed / multi-version / risk-rejected. Idempotent; clearly labels demo data.

Out of scope: real staging/production deploy, live venue data, real money, the worker process / Redis (not required locally), any new trading feature.

## 1. Grounding (reuse, don't reinvent)
- `scripts/verify_live_sdk.py` is the canonical Phase-5 developer E2E and the template for both the smoke script and the seeder: `_configure_database` (safe env: SQLite, test pepper, Redis/worker/collectors/execution OFF, `alembic upgrade head`) and `_seed_runtime` (User→StrategyAgent→AgentVersion→Vault→VaultRiskLimits→AgentDeployment→Venue→Market→MarketSnapshot→AgentApiKey via `generate_agent_key`; plaintext key only in-process, never printed).
- Lifecycle endpoints: create `POST /v1/agents` (`app/v1/routes.py`), version create/activate, deployment create, runtime credential `POST` (routes.py:1153), `GET /v1/runtime/capabilities|context`, `POST /v1/runtime/heartbeat`, `POST /v1/runtime/trade-intents` (`runtime_routes.py`). Paper intent's accepted terminal outcome is `EXECUTION_DISABLED` (paper scope) — the smoke asserts the structured intent + that outcome + idempotency replay, never a fill.
- Marketplace visibility: an agent shows only when `visibility='public'` + `published_at` set + not archived; reads come from `VaultMarketplaceMetrics` (`return_7d/30d`, `max_drawdown`, `deposits_open`, `runtime_status`, `nav_status`, …). The seeder upserts that table.
- Health `GET /health`; `/metrics` token-gated (WS3); admin endpoints require admin principal (WS2). No model-factory infra exists — build from `_seed_runtime`.
- Local run: `uvicorn app.main:app` on port 8000; SQLite; no Postgres/Redis needed.

## 2. Deliverable 1 — Smoke test script (19 checks)

New `scripts/smoke_launch.py` (LOCALLY EXECUTED). Reuses `verify_live_sdk`'s
safe-env setup and serves a loopback FastAPI in-process (or against a provided
`--base-url`). Prints a per-check PASS/FAIL table and exits non-zero on any
failure. Never prints the runtime credential (assert redaction). The **19
checks** (BINDING list):

1. `GET /health` → 200 `status=ok`.
2. `GET /health/venues` → 200, structured venue list.
3. OpenAPI served (`GET /openapi.json`) and byte-matches the committed
   `openapi/openapi.json` (reuses `scripts/export_openapi.py --check` semantics).
4. Create agent `POST /v1/agents` → 201/200 with an id.
5. Create + activate an `AgentVersion`.
6. Create an `AgentDeployment`.
7. Issue a deployment-bound runtime credential.
8. `GET /v1/runtime/capabilities` with the credential → 200 canonical scopes.
9. `GET /v1/runtime/context` → 200.
10. `POST /v1/runtime/heartbeat` → 200; heartbeat recorded.
11. `POST /v1/runtime/trade-intents` (paper) → structured intent + `EXECUTION_DISABLED`.
12. Idempotency replay: same `Idempotency-Key` → identical response (no double effect).
13. Read the intent / order back (`GET`), consistent with the submission.
14. Marketplace read (`/v1/marketplace/...` or `/marketplace/strategies`) returns a seeded public agent.
15. `/metrics` **with** the metrics token → 200; **without** it → 401/403 (auth enforced).
16. Admin denial: the runtime credential hitting an admin control endpoint → 403 (no privilege escalation).
17. Forbidden capability: the runtime credential cannot enable live mode / withdraw / rotate another agent's keys → blocked (reuses the WS1 forbidden-capability expectations at the HTTP layer).
18. Release-flag audit: `restricted_live_enabled` and `public_live_enabled` are **false** (asserted via config/status); no live execution reachable.
19. Credential redaction: the issued key's plaintext appears in **no** check output/log (mirrors `verify_live_sdk._credential_representations`).

Gated as a release test: `apps/api/app/tests/test_smoke_launch_gate.py` loads
the script via `importlib` (like `test_live_sdk_release_gate.py`) and asserts it
runs green — LOCALLY EXECUTED.

## 3. Deliverable 2 — Staging seeder (10 agents)

New `scripts/seed_demo.py` (LOCALLY EXECUTED, idempotent). All demo entities
carry a stable `demo-` slug/name prefix and a marker so they are unmistakably
demo data; reruns are get-or-create (idempotent). Populates, per agent,
User→StrategyAgent(`visibility='public'`, `published_at` set)→AgentVersion(s)→
AgentDeployment→Vault→VaultRiskLimits→(NavSnapshot history where used)→
optionally RiskDecision, and **upserts `VaultMarketplaceMetrics`**.

**Metrics approach (decision):** seed a short `NavSnapshot` history and run the
real `refresh_marketplace_metrics` where it is deterministic; where a specific
adversarial shape is needed (e.g. a precise drawdown), **directly upsert
`VaultMarketplaceMetrics`** with the target values. The script documents which
agents use which path so no fidelity claim is overstated.

The **10 agents** (BINDING) cover the required variety:
1. `demo-steady-momentum` — profitable, healthy, online.
2. `demo-market-neutral` — modestly profitable, online.
3. `demo-drawdown-recover` — **high max-drawdown** but recovering.
4. `demo-losing-trend` — **negative return_30d** (losing).
5. `demo-paused-ops` — **paused** deployment.
6. `demo-disconnected-rt` — **disconnected** (`runtime_status=offline`/stale heartbeat).
7. `demo-deposits-closed` — **deposits-closed** (`deposits_open=false`).
8. `demo-multiversion` — **multi-version** (≥2 `AgentVersion` rows, one active).
9. `demo-risk-rejected` — has a **risk-rejected** `RiskDecision` on record.
10. `demo-high-vol` — high volatility, mixed returns (variety filler; not profitable).

Never enables any live flag; never touches real wallets. Prints a summary of
what it created/updated (no secrets).

## 4. Deliverable 3 — Documentation set (18 documents) + quickstart + site scaffold

Docs are plain Markdown under `docs/v1/` (existing convention; no generator
today). WS6 adds a **docs index** and a lightweight **`mkdocs.yml`** site
scaffold for `docs.purp.win` (authored, **not** deployed → UNVERIFIED). The
**18 documents** (BINDING; REUSE existing where it already satisfies the doc,
NEW where marked):

1. **Quickstart** (NEW, `docs/v1/quickstart.md`) — clean-env agent
   create→connect→heartbeat→paper-intent, aligned with agent-kit
   `docs/quickstart.md`, ending at `EXECUTION_DISABLED`. No undocumented steps.
2. Authentication & sessions (NEW, `docs/v1/authentication.md`) — wallet login,
   runtime credentials, admin auth (summarize WS1/WS2).
3. Agent lifecycle (NEW, `docs/v1/agent-lifecycle.md`) — create/version/deploy/
   pause/resume/archive.
4. Runtime protocol — REUSE `runtime-protocol.md`.
5. API contract — REUSE `api-contract.md`.
6. Execution model — REUSE `execution-model.md`.
7. Vault accounting — REUSE `vault-accounting.md`.
8. Domain model — REUSE `domain-model.md`.
9. Admin controls — REUSE `admin-controls.md`.
10. Observability — REUSE `observability.md`.
11. Feature flags — REUSE `feature-flags.md`.
12. Security review — REUSE `security-review.md`.
13. Deploy config — REUSE `deploy-config.md` (WS5).
14. Alerts — REUSE `alerts.md`.
15. Database — REUSE `database.md`.
16. Reconciliation & recovery — REUSE `runbooks/reconciliation.md` + `recovery.md`.
17. Error codes & idempotency (NEW, `docs/v1/error-codes.md`) — the `V1Error`
    code catalog + idempotency/rate-limit behavior for SDK consumers.
18. SDK guide (NEW, `docs/v1/sdk-guide.md`) — using `@purp/agent-kit`
    (install, connect via `PURP_AGENT_API_KEY`, heartbeat loop, submit intent),
    cross-linking the agent-kit README.

Plus `docs/v1/README.md` (the index / table of the 18) and `mkdocs.yml`
(nav referencing the 18; `docs.purp.win` is the intended site — not built/served
here, DOCUMENTED/UNVERIFIED).

## 5. Cross-repo / ownership
All WS6 work is in the backend `purp` repo (`scripts/`, `apps/api/app/tests/`,
`docs/`). The quickstart references the agent-kit CLI but does not modify that
repo. Delegation: (1) smoke script + gate test → one worker; (2) seeder → one
worker; (3) docs set + index + mkdocs → one worker. The three tasks own
disjoint paths (`scripts/smoke_launch.py`+gate test / `scripts/seed_demo.py` /
`docs/`), so they can run concurrently. The orchestrator writes the WS6
verification doc and runs the full suite.

## 6. Acceptance (workstream end)
```text
smoke script runs green locally (19/19)
→ seeder run into a clean local DB: 10 labeled agents, all variety present, idempotent on rerun
→ clean-env quickstart reproduces create→connect→heartbeat→paper-intent
→ 18-document set complete + indexed
→ one complete backend full suite (directly observed)
→ whole-workstream review
→ freeze
```
Freeze requires: full backend suite directly observed (≥ WS5 baseline, 0 failed);
smoke gate green; seeder idempotency demonstrated; clean tree; honest evidence.

## 7. Evidence categories
- Smoke script + gate, seeder + its run: **IMPLEMENTED / LOCALLY EXECUTED** (local loopback + SQLite only; staging is UNVERIFIED).
- Docs + index: **IMPLEMENTED / DOCUMENTED**. `docs.purp.win` site live: **UNVERIFIED**.
- Quickstart reproduction: **LOCALLY EXECUTED** (transcript captured).
