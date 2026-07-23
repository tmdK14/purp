# Phase 3 Verification Evidence

The executed verification record for Phase 3 (trade intents, risk engine,
realistic paper execution). This document sits alongside — and never replaces —
`phase2-verification.md`.

- **Date:** 2026-07-24
- **Scope:** paper-only Phase 3 across three repositories
- **Outcome:** final whole-branch review returned **APPROVED FOR PHASE 3
  COMPLETION**; all 13 acceptance criteria proven by named tests; zero
  Critical / zero Important findings open. Nothing pushed, published,
  deployed, merged, or tagged.

## Heads under verification

| Repo | Base | Head | Commits |
|---|---|---|---|
| purp (backend) | `34b22eb` | `6f7ee468168a85bbc9b97f094c09161dbdf594a4` | 14 |
| purp-agent-kit | `91619e2` | `64e17039930082e0a670dce987c76d9a738f0aa3` | 3 |
| purp-app | `126e4b7` | `a959f211cb3395a5923d5a8b002d61799f4eb088` | 1 |

Pin graph (acyclic, terminating): kit → backend `6f7ee46` (consumes only the
byte-invariant `openapi.json`, hash-self-checking); app → the same contract
byte-for-byte. Contract SHA-256
`d85fbfe9c8f8b00288ea1bfa1e0daf4c4f585faa21cdb8b59d3438ac298baf6b`,
610,696 bytes, byte-identical across all three repositories.

## Execution environment

Windows 10, SQLite, Node 24.13.1, Python 3.14 venv. The same locally-verified
scope as the Phase 2 approval; see UNVERIFIED below.

## Contract state

- Runtime protocol **3.0**, default-deny: exactly 3.0 + SDK 0.3.x is
  SUPPORTED; protocol 2.0 and everything else receives **426
  UPGRADE_REQUIRED** with an actionable message. Verified by probe matrix
  (2.0/1.0/4.0/3.1/garbage/empty — never a 500).
- Vocabulary `action` ∈ {open,increase,reduce,close} × `side` ∈ {long,short};
  zero buy/sell tokens in the contract (grep-verified).
- Drift checks are mandatory release gates: the backend suite runs the
  exporter's `--check` against the **committed** contract (byte-flip verified
  RED); kit generation verifies the pinned hash before generating; app
  `api:check` gates its copy.

## The 13 acceptance criteria — all PROVEN

| # | Criterion | Proving test |
|---|---|---|
| 1 | Sample agent submits an intent | kit `examples/basic-agent/test/agent.test.ts` |
| 2 | Valid intent passes risk | `test_approved_intent_returns_an_order_id_and_executes` |
| 3 | Invalid intent rejected with stable code | `test_rejected_intent_returns_stable_code_with_limit_and_requested` |
| 4 | Duplicate intent cannot execute twice | `test_concurrent_duplicate_intents_create_exactly_one_order` (8 threads) |
| 5 | Paper order includes fees and slippage | `test_buy_starts_from_ask_and_adds_slippage` |
| 6 | Fill updates position | position/fill integration tests |
| 7 | Position updates PnL | `test_reduce_long_realizes_pnl_pro_rata`, unrealized-PnL tests |
| 8 | Disconnect enters close-only state | `test_disconnect_cancels_non_terminal_orders_and_locks` |
| 9 | Pause prevents new risk (owner policy: hard runtime gate + owner-side close) | `test_paused_agent_blocks_runtime_reduce_but_owner_close_succeeds` |
| 10 | SSE displays lifecycle events | `test_full_lifecycle_streams_in_order_over_sse` + redaction test |
| 11 | Fixed precision everywhere | `test_phase3_money.py`; floats rejected by type |
| 12 | No real venue order can be submitted | four independent layers, all tested (below) |
| 13 | Tests pass | 1326 / 342 / 57 (below) |

## The no-real-order property (four layers, all active and tested)

1. Database CHECK: `Order.execution_mode IN ('paper','shadow')` — the sole
   schema-level gate, deliberately separate from the unconstrained `venue`.
2. Adapter registry allowlist: anything but paper/shadow raises
   `EXECUTION_DISABLED`.
3. Release gate: `pkgutil.walk_packages` scan asserts no live/real adapter
   symbol anywhere in the execution package, including sub-packages.
4. AST gate: no `Order(` construction outside the order store and execution
   package, so no path can bypass `risk.engine.evaluate`.

The single deliberate engine-skip is the owner-side close
(`POST /v1/agents/{agent_id}/positions/{market}/close`): wallet-authenticated,
reduce-only by construction (direction and size from the position row), still
routed through the adapter, order store and DB CHECK. Adversarial review could
not make it open, increase, or reverse a position.

## Executed verification at the final heads

### purp (backend)
- `pytest -q`: **1326 passed, 1 skipped**, 26 warnings.
- `scripts/export_openapi.py --check`: current (exit 0), and enforced in-suite.
- p95 risk evaluation ≈ 0.11 ms (documented target 25 ms); submit path 48
  queries (pinned ceiling 63); owner list endpoints O(1) in row count.

### purp-agent-kit
- `npm test`: **342 passed** (14 files). `npm run pack:verify`: passed
  end-to-end, including executing the packed sample's dist for one cycle and
  terminating it. `npm run protocol:check`: no drift, hash verified.
- SDK/CLI/protocol/starter at **0.3.0**, packable, `private: true` asserted on
  all four artifacts. No publish.

### purp-app
- `api:check` synchronized; `tsc --noEmit` clean; `npm test`: **57 passed**;
  Playwright **5 passed**; static build **12/12**.

## Owner decisions recorded during the phase

- **Vocabulary break** (pre-authorized): buy/sell removed, never aliased;
  Phase 2 clients receive 426.
- **`execution_mode` split from `venue`** so adding a market can never widen
  the safety constraint.
- **Pause policy:** a paused agent's runtime submits nothing; the
  owner-side close endpoint is the configured reduce-only closing path.
- **`positions.exited_quantity`** added (quantity-weighted exit price needs a
  persisted weight).

## Open items carried forward (all ruled acceptable by the final review)

Order-splitting is cheaper than one order of the same size (stateless impact
model; needs cross-window accounting); the legacy-purge DML never executes
under a PostgreSQL dialect locally (ANSI; CI-only); `parse_money` accepts
PEP-515 underscores (internal codec; wire is Pydantic-validated); the
`BookQuote` is persisted as decimal strings inside `rules_evaluated` rather
than a typed column (future migration); duplicate-intent losers may see
REPLAY or CONFLICT depending on interleaving (safety invariant holds:
exactly one intent/decision/order); the legacy launchpad `PositionOut`
carries float fields (documented deferred debt); scope-model cleanup
(`orders:write` vs `trade:propose`) and 404s using `VALIDATION_ERROR`;
disconnect under a higher-precedence lock emits no event; SQLite's
`Numeric(38,18)` float round-trip (production is PostgreSQL).

## UNVERIFIED (disclosed; the same environments as the Phase 2 record)

PostgreSQL 16, Redis 7, Ubuntu/POSIX, clean Windows runner, Node 20,
Python 3.12, and any GitHub Actions run. POSIX signal delivery and file-mode
bits verified via injected dependencies only. All cross-repo pins reference
local-only commits; nothing has been pushed, so remote CI cannot run yet.

## Prohibitions still in force

No push, npm publish, deploy, merge, or tag has been performed. These remain
gated on separate explicit owner authorization.
