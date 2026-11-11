# Plan 6A migration import-dependency (Stack 1 merge blocker)

Several Plan 6A Alembic migrations **import live application modules at load
time**. Alembic loads every revision script to resolve the graph, so these
migrations fail with `ModuleNotFoundError` unless the Plan 6A application is on
`PYTHONPATH`. Historical migrations that import evolving application code are
fragile (the app changes; migrations must stay executable at any future point,
and a re-derived CHECK constraint can silently change history).

This is **not** fixed in Stack 0 (the analysis harness works around it via
`--app-path`). It is an **explicit Stack 1 merge condition**: make the Plan 6A
migrations self-contained before they are integrated onto `main`.

## Findings (28 migrations scanned; 10 import `app.*`)

| Revision | File | Imported module(s) | Why | Risk | Proposed remediation |
|---|---|---|---|---|---|
| `live01agent01` | `…live01_agent_domain.py` | `from app.trading.domain.states import AgentState` | Builds `_AGENT_STATE_NAMES` for a CHECK constraint | `app.trading` absent at load → hard `ModuleNotFoundError`; enum drift can change a historical CHECK | (a) inline a **frozen** literal tuple of state names |
| `live02exec01` | `…live02_execution_ledger.py` | `from app.trading.domain.states import OrderState` | Builds `_ORDER_STATE_NAMES` for a CHECK constraint | Same | (a) inline a frozen literal tuple |
| `live04sigemg01` | `…live04_signer_emergency.py` | `import app.v1.models` | Real use: `app.v1.models.PreciseNumeric(38,18)` column type | `app.v1.models` evolves; import executes at load | (b) frozen migration-safe `PreciseNumeric` (or inline local) — preserve precision 38 / scale 18 |
| `live05fundfee01` | `…live05_funding_fees.py` | `import app.v1.models` | Real use: `PreciseNumeric` on ~16 columns | Same | (b) frozen migration-safe type |
| `live06ownbind01` | `…live06_ownership_bindings.py` | `import app.v1.models` | **Unused** (dead import) | Pure fragility, zero functional need | (a) delete the unused import |
| `live07backtest01` | `…live07_backtests.py` | `import app.v1.models` | **Unused** | Same | (a) delete |
| `live08authhard01` | `…live08_auth_hardening.py` | `import app.v1.models` | **Unused** | Same | (a) delete |
| `live09feescope01` | `…live09_fee_agent_scope.py` | `import app.v1.models` | **Unused** | Same | (a) delete |
| `live10feetx01` | `…live10_fee_tx_guard.py` | `import app.v1.models` | **Unused** | Same | (a) delete |
| `live11walletbind01` | `…live11_wallet_bindings.py` | `import app.v1.models` | **Unused** | Same | (a) delete |

All other Plan 6A migrations (baseline through `ws2admin0001`, `live03coord01`,
`live12privywallet01`, `live13apikeybind01`, `live14privyauth01`) import only
stdlib + `sqlalchemy`/`sqlmodel`/`alembic` and are migration-safe. No migration
imports config/settings, network/IO, venue, signer runtime, or first-party
packages beyond the two `app` cases above.

## Recommended Stack 1 remediation
Introduce a single **frozen, migration-only helper module** (e.g. state-name
tuples + a `PreciseNumeric` alias captured at the revision's point in history) and
repoint `live01/02/04/05` at it; delete the six unused `app.v1.models` imports.
Verify by running `alembic upgrade head` (or this repo's harness) with the Plan 6A
app **absent** from `PYTHONPATH` — it must succeed. For the enum-derived CHECK
constraints, the frozen literals must capture the values **as of that revision**,
not the current enum (re-deriving from live code is the bug).
