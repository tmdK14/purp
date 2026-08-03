# Plan 6A — paper-removal inventory & sequenced deletion plan

Date 2026-08-04 (UTC), branch `live-trading/plan-6a`.

## Current runtime state (safety property already met)
The product runtime is **fail-closed**: no paper/simulation code path executes.
Proven by `app/tests/trading/test_no_simulation_runtime.py`,
`test_paper_archival.py` (25) and the new `test_phase11_live_guards.py` /
signer `test_phase11_denials.py` (14): `adapter_for` refuses all modes;
`require_port(None)` raises `ExecutionUnavailable` ("refusing to simulate"); the
signer never returns a fabricated success; paper config cannot select paper mode;
withdrawal + mainnet denied. Frontend `scan-no-paper.mjs` is clean.

The remaining work is **complete deletion of dead/archived paper scaffolding**
from active code (not merely fail-closed). This is a large, ordered refactor.

## Active paper-reference surface (excluding tests, alembic migrations, docs)
Measured via `rg` on 2026-08-04 (`\bpaper\b|simulated|synthetic|PaperVault|PAPER_USDC`):

| Area | ~refs | Nature |
|---|---:|---|
| `apps/api/app/v1` | 161 | Legacy paper/shadow engine (execution-disabled): models, schemas, routes (`/paper-balance`, `/paper-grants`), vault portfolio/earnings/fees computed off paper balances, `mode`/`environment` enums defaulting to "paper". |
| `packages` (generated client + trading core) | 82 | Generated OpenAPI client enums (`paper`/`shadow`/`PAPER_USDC`/`simulated_*`) — regenerate AFTER backend surface changes. |
| `apps/api/app/services` | 63 | `agent_runtime` paper-archival branch; misc references. |
| `apps/api/app/api` | 28 | Launchpad routes: `AgentDecision.paper`, `AgentPositionSnapshot.paper`, "forward paper test" trigger. |
| `apps/api/app/models.py` | 20 | `PaperVault`, `PaperVaultSnapshot`, `AgentDeployment.mode/environment="paper"`, synthetic `starting_equity_usd`, `AgentDecision.paper` etc. |
| `apps/api/app/jobs` | 9 | `wallet_intelligence._reconcile_paper_vaults`, `vault_accounting._active_paper_vaults` (paper NAV snapshots). |
| `apps/web` / `apps/app` | 5 / 4 | Redirect-stub comments only (no live paper UI). |

## Sequenced deletion plan (must stay green + not break deployed staging)
Ordered because the generated client derives from OpenAPI which derives from the
backend surface. Each step is an independently-verifiable increment.

1. **Reject, don't ignore** — turn the deprecated paper env vars
   (`PURP_PAPER_TRADING_ENABLED` etc., `app/config.py`) from warn-and-ignore into
   a startup **rejection** (fail-closed) so paper config is refused, not silently
   dropped. + test.
2. **Jobs** — delete `_reconcile_paper_vaults` (wallet_intelligence) and
   `_active_paper_vaults` paper NAV snapshots (vault_accounting); remove their
   scheduling. + update job tests.
3. **Launchpad read models** — remove `paper` fields from `AgentDecision` /
   `AgentPositionSnapshot` API output and the "forward paper test" trigger;
   source decisions/positions from venue fills/reconciler only.
4. **V1 endpoints/schemas** — remove `/paper-balance`, `/paper-grants`, Paper*
   schemas, `PAPER_USDC`, `simulated_*` fields; change `mode`/`environment`
   enums so "paper"/"shadow" are not selectable (reject on input).
5. **Models** — drop `PaperVault*` model usage from active queries; keep the
   underlying tables as archived (a NEW forward migration may drop columns/tables
   only if history stays intact — historical migrations remain immutable).
6. **Regenerate** OpenAPI (`scripts/export_openapi.py`) → regenerate the
   `packages` client → drift check green.
7. **Frontend** — remove residual redirect-stub comments; keep the
   `LIVE TESTNET — TEST ASSETS HAVE NO VALUE` labeling (Phase 9).
8. **Final proof** — re-run the `rg` inventory; only alembic `versions/**` and
   `docs/**` may still match. Extend `test_no_simulation_runtime.py` /
   `scan-no-paper.mjs` to assert the active surface is zero.

Historical Alembic migrations under `apps/api/alembic/versions/**` remain
immutable (deleting them would corrupt DB history); no active import/route/
query/job/UI may depend on the paper tables after step 8.

Status: steps not yet executed this session (fail-closed safety already in place;
wiring gaps prioritized first). This is the authoritative map for the deletion
pass.
