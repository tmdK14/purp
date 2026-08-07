# Simulation-Removal Inventory (Plan 1)

> **Plan 2 update (2026-08-01):** System B was **retired**. The five donor
> files (`services/execution.py`, `services/reconciliation.py`,
> `services/agent_live.py`, `jobs/execution_reconciliation.py`,
> `api/routes_execution.py`) and their dead schemas/config/tests were deleted
> after the new Lighter adapter + authoritative reconciler replaced their
> behavior. The legacy tables (`agent_trading_accounts`, `execution_intents`,
> `execution_fills`, `position_reconciliations`) are **retained** (no writers
> remain); their removal is deferred to a later explicit migration after
> retention/rollback review. `test_credential_boundary` now enforces an empty
> quarantine and asserts the donor files are gone.


**Date:** 2026-08-01
**Scope:** Backend (`apps/api`). Frontend removal is Plan 5 (`purp-app` repo).
**Policy:** Archive, do not destroy. Historical backtesting is preserved.
Legend: **delete** = remove file/branch; **freeze** = keep code for Plan 2/3
donor use but make unreachable from workers and public APIs; **archive** =
keep data read-only, remove write paths; **keep** = unchanged (backtest/data
infrastructure); **move** = relocate into isolated backtest namespace.

## System A — V1 vault simulation (primary target)

| Path | Symbol / route | Runtime use | Action | Replacement |
|---|---|---|---|---|
| `app/v1/execution/paper.py` | `PaperExecutionAdapter` | Forward paper fills | **delete** | Live-only execution port (`app/trading/ports/execution.py`) |
| `app/v1/execution/shadow.py` | `ShadowExecutionAdapter` | Shadow (no-settle) fills | **delete** | none — shadow mode removed |
| `app/v1/execution/model.py` | `PriceQuote`, `price_market_order`, `price_limit_order`, `slippage_bps`, `_impacted_price`, `_fee` | Simulated fill pricing (paper/shadow/paper-engine only) | **delete** (Task 1 dependency check: the historical backtester `services/route_testing.py` is self-contained and does not import this module) | Live venue fills (Plan 2) |
| `app/v1/execution/model.py` | `BookQuote`, `synthesize_book` | Market-snapshot data shaping consumed by the risk engine (`v1/risk/context.py`) — not fill simulation | **keep** (retained in a slimmed `model.py`); Plan 2 replaces `synthesize_book` input with authoritative venue book data | Plan 2 |
| `app/services/route_testing.py` | `historical`, `replay` backtests (already rejects other test types) | Historical backtesting | **keep** — designated isolated backtest namespace; new gate: live execution code must not import it | — |
| `app/v1/execution/interface.py` | `SIMULATED_MODES`, `adapter_for` allowlist | Simulation-only seam | **replace** | Live-only resolution; unavailable ⇒ `ExecutionUnavailable` |
| `app/jobs/paper_engine.py` | `run_paper_engine_cycle`, marking/limit-fill/funding/expiry loops | Background paper engine | **delete**; remove from `main.py` lifespan + worker startup | none |
| `app/v1/vaults/paper_balances.py` | paper investor balances | Paper accounting writes + routes | **archive** — remove routes/write paths; keep read-only internal accessor | Live funding (Plan 4) |
| `app/v1/vaults/deposits.py`, `withdrawals.py` | paper deposit/withdraw flows | Paper-only flows (flags default off) | **archive** (write paths removed) | Live funding (Plan 4) |
| `app/models.py` | `paper_vaults`, `paper_vault_snapshots` tables | Legacy paper vaults | **archive** (tables kept, writers removed) | — |
| `app/v1/models.py` | `paper_balances`, `paper_balance_entries` | Paper ledger tables | **archive** (tables kept, writers removed; deprecation note in model docstrings) | Live ledgers (Plans 2/4) |
| `Vault.mode` CHECK (`paper`/`shadow`) | schema-level simulation lock | Constrains vault modes | **keep in Plan 1** (no live vaults yet); altered by Plan 2 migration together with the live execution ledger | Plan 2 |
| `Order.execution_mode` CHECK (`paper`/`shadow`) | same | same | **keep in Plan 1**; altered in Plan 2 | Plan 2 |
| `app/config.py` | `paper_trading_enabled`, `shadow_mode_enabled`, `paper_deposits_enabled`, `paper_withdrawals_enabled`, `v1_paper_initial_balance`, `allow_mock_fallback` | Simulation feature flags | **delete** from active configuration/startup validation; retain compatibility parsing only (env var accepted, ignored, deprecation warning, never activates behavior) | none |
| `app/v1/feature_flags.py` | paper/shadow flags incl. `EMERGENCY_FLAGS` members | Flag plumbing + admin API | **delete** paper/shadow entries | Live flags arrive with later plans |
| `/paper-vaults`, `/paper-vaults/{id}/tick` routes | paper vault API | Public API | **delete** | — |
| `route_tests` `TestType = forward_paper` | forward paper strategy tests | Forward simulation | **delete** `forward_paper`; `historical`/`replay` **keep** | — |
| Marketplace/explore endpoints (`routes_launchpad.py`, `routes_marketplace.py`, v1 marketplace metrics) | paper-derived performance/rankings | Consumer-facing simulated performance | **modify** — exclude archived paper performance from active consumer responses | Live metrics (Plans 2/5) |

## System B — agent runtime simulation and guarded live bridge (donor code)

| Path | Symbol | Runtime use | Action | Notes |
|---|---|---|---|---|
| `app/services/agent_runtime.py` | inline fill synthesis in `_maybe_enter` / `_close_position`; equity mutation on `AgentDeployment.equity_usd` | Forward simulated fills ("fallback to simulation") | **replace** — decision cycle emits `OrderIntent` to the live-only port; no inline fills | Port unavailable ⇒ `ExecutionUnavailable` ⇒ safe pause |
| `app/services/agent_live.py` | `SHADOW_STATUS`, `_record_shadow`, `count_shadow_decisions`, `MODES=("paper","shadow","live")`, `bridge_decision` | Shadow gating + legacy live bridge | **freeze** — unreachable from workers/APIs after Plan 1; executor/reconciliation logic is Plan 2 donor material | Do not delete before Plan 2 harvest |
| `app/services/execution.py` | `HyperliquidExecutor`, `LighterExecutor`, `create_execution_intent`, env-var `key_ref` credential loading | Legacy live path (gated off) | **freeze** — no call sites from active workers or public APIs; **no environment-variable venue credential reachable from the new execution path** | Plan 2 absorbs Lighter logic into `app/venues/lighter/`; Plan 3 replaces credential custody |
| `app/jobs/agent_worker.py` | `run_due_deployments_once` → paper/shadow/live dispatch | Worker loop | **modify** — skip and archive paper/shadow deployments; live blocked until new stack exists | Worker keeps non-trading duties |
| `app/jobs/execution_reconciliation.py` | `sync_open_execution_intents_once` | Legacy intent sync | **freeze** (donor for Plan 2 reconciler); removed from worker startup | — |
| `app/services/reconciliation.py` | venue state fetch, kill-switch on loss breach | Legacy reconciliation | **freeze** (Plan 2 donor) | — |
| `app/models.py` | `AgentDecision.paper`, `AgentPositionSnapshot.paper` flags | Paper markers on historical rows | **archive** — rows preserved; new forward writes stop | — |
| `app/config.py` | `execution_enabled`, `agent_live_venues`, `agent_live_beta_addresses`, `agent_shadow_min_decisions`, `agent_live_max_order_usd` | Legacy live gates | **freeze** — retained solely by frozen modules; unused by the new path; removed in Plan 2/3 when donors are absorbed | — |
| `scripts/verify_live_sdk.py`, `app/tests/test_live_sdk_release_gate.py` | SDK pin verification | Release gate | **keep** (still correct for Plan 2) | — |

## Kept (not simulation)

| Path | Reason |
|---|---|
| Historical backtesting: `route_tests` (`historical`, `replay`), backtest services | Explicitly preserved by the design |
| `app/services/fallback.py` | Market-data source fallback, not execution simulation |
| `app/tests/**` fixtures/mocks | Test-only; the no-simulation source guard excludes `app/tests/` |
| `contracts/robinhood-vaults/TestnetMockUSD.sol` | Testnet faucet token, out of backend runtime scope (reviewed in Plan 6) |

## Release-gate tests replaced

| Old gate | Fate | New gate |
|---|---|---|
| `app/tests/test_phase3_execution_adapter.py` (asserts **no live adapter may exist**, paper/shadow allowlist) | **replace** | `app/tests/trading/test_no_simulation_runtime.py`: no paper/shadow adapter importable; live-only contracts; forbidden-symbol scan; no fallback-to-simulation; live code cannot import `app.backtest.*` |
| `app/tests/test_phase4_paper_balances.py` (paper runtime behavior) | **replace** | archived-table immutability tests (application services cannot mutate archived paper records) |
| `app/tests/test_v1_forbidden_capabilities.py` | **update** | withdrawal/transfer prohibitions retained; paper-mode expectations removed |
| Paper-engine / shadow-adapter unit tests | **delete** | superseded by the above |
