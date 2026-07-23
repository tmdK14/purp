# Phase 3 — Trade Intents, Risk Engine and Realistic Paper Execution

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the complete, risk-gated path from an agent decision through a trade intent, deterministic risk validation, realistic paper execution, position and PnL accounting, runtime events, and the developer workspace — with no path that bypasses the risk engine and no path that can reach a real venue.

**Architecture:** A single orchestration entry point (`app/v1/trade_intents.py`) owns the transaction. It claims durable idempotency, loads one batched risk context, runs an ordered deterministic rule chain, persists a `RiskDecision` for every outcome, and only then hands an approved intent to an `ExecutionAdapter` selected by vault mode. `PaperExecutionAdapter` prices from Purp's existing normalized market cache using a documented, deterministic spread/slippage/fee model. Fills flow into an append-only order/fill store and a fixed-precision position accountant that maintains weighted-average entry, realized and unrealized PnL, fees, and funding. Every stage emits a `RuntimeEvent`, which the existing SSE ticket stream already carries to the owner workspace.

**Tech Stack:** FastAPI + SQLModel + SQLAlchemy 2 + Alembic (Python), `Decimal` fixed precision throughout, pytest. TypeScript SDK/CLI (npm workspaces, vitest, tsup). Next.js frontend (vitest + Playwright).

## Global Constraints

- **No real venue order may ever be submitted.** No live adapter is implemented in this phase. `RealExecutionAdapter` must not exist, even as a stub.
- **No runtime may bypass the risk engine.** Every code path that creates an `Order` must go through `risk.engine.evaluate` first; a release gate test enforces this by AST scan.
- **All financial values are `Decimal`** with `Numeric(38, 18)` storage and decimal-string transport. Never `float`. Never `float` in an intermediate.
- **Every state-changing runtime request requires an `Idempotency-Key`** header, 8–200 chars, `^[A-Za-z0-9._:-]+$`, rejected if secret-shaped.
- **Paper and shadow results stay visibly separate** — `Order.execution_mode` is `paper` or `shadow` (the database CHECK that is the "no real order" gate), while `Order.venue` names the book that priced the order and is deliberately unconstrained; a `shadow` order must name one. Shadow rows never affect vault NAV, positions, or public performance.
- **Runtime protocol version becomes `3.0`**; SDK and CLI become `0.3.0`. Minimum protocol `3.0`. Phase 2 `2.0` runtimes receive `UPGRADE_REQUIRED`.
- **Trade-intent vocabulary is `action` ∈ {open, increase, reduce, close} × `side` ∈ {long, short}.** The Phase 2 `side: buy|sell` vocabulary is removed, not aliased.
- Precision: quantities and prices quantized to 18 dp; USD notionals quantized to 18 dp; basis points are integers.
- Migrations must be reversible and must pass on both SQLite and PostgreSQL 16.
- OpenAPI is the single generation root: backend → protocol → SDK → CLI/frontend. Regenerate, never hand-edit.
- Nothing is pushed, published, deployed, merged, or tagged.

---

## File Structure

### purp (backend)

| File | Responsibility |
|---|---|
| `apps/api/alembic/versions/20260723_1200_phase3_execution.py` | One reversible migration for all Phase 3 schema |
| `apps/api/app/v1/models.py` (modify) | New columns + `VaultRiskState`, `PositionFundingAccrual` tables |
| `apps/api/app/v1/money.py` (create) | Quantization, decimal-string codec, accounting invariants |
| `apps/api/app/v1/risk/__init__.py` (create) | Package exports |
| `apps/api/app/v1/risk/context.py` (create) | One batched load of everything the rules need |
| `apps/api/app/v1/risk/rules.py` (create) | 25 individually testable pure rule functions |
| `apps/api/app/v1/risk/engine.py` (create) | Ordered evaluation, decision persistence, per-rule timing |
| `apps/api/app/v1/risk/codes.py` (create) | `RiskRejectionCode` stable enum |
| `apps/api/app/v1/risk/state.py` (create) | Close-only / daily-loss / drawdown / disconnect transitions |
| `apps/api/app/v1/execution/__init__.py` (create) | Package exports |
| `apps/api/app/v1/execution/interface.py` (create) | `ExecutionAdapter` protocol + DTOs |
| `apps/api/app/v1/execution/model.py` (create) | V1 liquidity, slippage and fee model |
| `apps/api/app/v1/execution/paper.py` (create) | `PaperExecutionAdapter` |
| `apps/api/app/v1/execution/shadow.py` (create) | `ShadowExecutionAdapter` |
| `apps/api/app/v1/orders.py` (create) | Order + fill lifecycle store, dedup, out-of-order safety |
| `apps/api/app/v1/accounting.py` (create) | Position math and invariants |
| `apps/api/app/v1/trade_intents.py` (create) | Orchestration: intent → risk → execution → events |
| `apps/api/app/v1/runtime_telemetry.py` (modify) | Keep decisions/logs; delegate intents to `trade_intents.py` |
| `apps/api/app/v1/runtime_routes.py` (modify) | New/updated intent + order endpoints |
| `apps/api/app/v1/schemas.py` (modify) | Phase 3 request/response models |
| `apps/api/app/v1/routes.py` (modify) | Owner-side workspace reads |
| `apps/api/app/v1/events.py` (create) | Typed runtime-event emitters for the lifecycle |
| `apps/api/app/v1/metrics_timing.py` (create) | Stage/rule timing histograms |
| `apps/api/app/jobs/paper_engine.py` (create) | Mark price, limit eval, funding, expiry, consistency |
| `apps/api/docs/…` → `docs/v1/execution-model.md` (create) | Documented V1 liquidity/slippage/fee model |
| `apps/api/app/tests/test_phase3_*.py` (create) | Unit, integration and failure suites |

### purp-agent-kit

| File | Responsibility |
|---|---|
| `packages/protocol/src/**` (regenerate) | From new `openapi.json` |
| `packages/sdk-typescript/src/client.ts` (modify) | Typed intent/order/position methods, abort, no POST retry |
| `packages/sdk-typescript/src/errors.ts` (modify) | `RiskRejectedError`, `DuplicateIntentError` |
| `examples/basic-agent/src/**` (modify) | Risk-aware sample agent |

### purp-app

| File | Responsibility |
|---|---|
| `lib/generated/**` (regenerate) | From new `openapi.json` |
| `components/v1/trading-panel.tsx` (create) | Intents, decisions, orders, fills, positions |
| `components/v1/risk-banner.tsx` (create) | Close-only / daily-loss / drawdown warnings |
| `components/v1/agent-workspace.tsx` (modify) | Mount the new panels + event stream |

---

## The V1 liquidity, slippage and fee model (normative)

This is the contract implemented in `execution/model.py` and documented in
`docs/v1/execution-model.md`. It is deterministic: identical inputs always
produce identical outputs, with no randomness and no wall-clock dependence.

Inputs per market, from the existing normalized snapshot row:
`mark_price`, `best_bid`, `best_ask`, `recent_volume` (rolling 24h), `spread_bps`.

**Reference price.** When top-of-book is fresh, a buy references `best_ask` and
a sell references `best_bid`. When top-of-book is `null` but the row itself is
fresh, synthesize a book from `mark_price` and a floor spread:

```
half_spread = mark_price * SYNTHETIC_SPREAD_BPS / 20000    # 8 bps default
ask = mark_price + half_spread
bid = mark_price - half_spread
```

**Participation.** Depth available in one fill window is a fixed fraction of
rolling volume:

```
window_liquidity = recent_volume * PARTICIPATION_RATE      # 0.0005 default
participation    = order_notional / window_liquidity       # 0 when volume is 0 → treat as fully illiquid
```

**Slippage.** Linear-plus-square-root impact in basis points, capped:

```
slippage_bps = BASE_IMPACT_BPS
             + LINEAR_IMPACT_BPS * participation
             + SQRT_IMPACT_BPS   * sqrt(participation)
slippage_bps = min(slippage_bps, MAX_MODEL_SLIPPAGE_BPS)   # 500 default
```

`sqrt` is computed with `Decimal.sqrt()` under a 28-digit context and then
quantized to 18 dp, so it is exactly reproducible.

**Execution price.**

```
buy  fill_price = reference * (1 + slippage_bps / 10000)
sell fill_price = reference * (1 - slippage_bps / 10000)
```

**Fees.** Always additive to cost, never netted into price:

```
fee = |fill_notional| * TAKER_FEE_BPS / 10000              # market + crossing limit
fee = |fill_notional| * MAKER_FEE_BPS / 10000              # resting limit that fills later
```

**Partial fills.** If `participation > 1`, only `window_liquidity` worth fills
in this window; the remainder stays `partially_filled` and is retried by the
limit-evaluation job (market orders with `ioc` cancel the remainder, `fok`
reject the whole order).

**Limit orders.** Fill only when the market crosses: a buy limit fills when
`best_ask <= limit_price`, a sell limit fills when `best_bid >= limit_price`.
The fill price is the better of the limit and the crossed book price — never
simply the limit. `ioc` cancels any unfilled remainder immediately; `fok`
rejects unless the whole quantity fills in one window; `gtc` rests until
expiry.

**Funding.** Perpetual funding accrues per position on the funding job at
`funding_rate * position_notional * elapsed_hours / 8`, signed against the
position side, recorded as a `PositionFundingAccrual` row and applied to
realized PnL.

**Constants** (`execution/model.py`, all overridable per-vault later):

```
SYNTHETIC_SPREAD_BPS   = 8
PARTICIPATION_RATE     = Decimal("0.0005")
BASE_IMPACT_BPS        = Decimal("1")
LINEAR_IMPACT_BPS      = Decimal("40")
SQRT_IMPACT_BPS        = Decimal("25")
MAX_MODEL_SLIPPAGE_BPS = Decimal("500")
TAKER_FEE_BPS          = Decimal("5")
MAKER_FEE_BPS          = Decimal("2")
```

---

## Rejection codes (normative)

`app/v1/risk/codes.py`:

```
AGENT_PAUSED                   DEPLOYMENT_NOT_RUNNING       RUNTIME_DISCONNECTED
VAULT_PAUSED                   STALE_MARKET_DATA            MARKET_NOT_ALLOWED
ORDER_TYPE_NOT_ALLOWED         INVALID_ORDER                MAX_ORDER_EXCEEDED
MAX_POSITION_EXCEEDED          MAX_MARKET_EXPOSURE_EXCEEDED MAX_TOTAL_EXPOSURE_EXCEEDED
MAX_LEVERAGE_EXCEEDED          INSUFFICIENT_BALANCE         DAILY_LOSS_LIMIT
DRAWDOWN_LIMIT                 SLIPPAGE_TOO_HIGH            RATE_LIMIT
COOLDOWN_ACTIVE                CLOSE_ONLY_MODE              DUPLICATE_INTENT
```

Every rejection response carries `code`, `message`, `limit_value` (the relevant
configured limit as a decimal string) and `requested_value` (the requested
magnitude), both omitted when disclosing them would leak another tenant's data.

---

## Rule evaluation order (normative)

`app/v1/risk/engine.py` evaluates in exactly this order and stops at the first
rejection. Rules 1–8 are gate rules run before any market or NAV I/O.

| # | Rule fn | Code on failure |
|---|---|---|
| 1 | `rule_schema_valid` | `INVALID_ORDER` |
| 2 | `rule_key_authenticated` | (raises `RUNTIME_AUTH_REQUIRED` upstream) |
| 3 | `rule_scope_present` | (raises `SCOPE_DENIED` upstream) |
| 4 | `rule_deployment_running` | `DEPLOYMENT_NOT_RUNNING` |
| 5 | `rule_agent_not_paused` | `AGENT_PAUSED` |
| 6 | `rule_vault_not_paused` | `VAULT_PAUSED` |
| 7 | `rule_idempotency_valid` | `DUPLICATE_INTENT` |
| 8 | `rule_rate_limit` | `RATE_LIMIT` |
| 9 | `rule_market_data_fresh` | `STALE_MARKET_DATA` |
| 10 | `rule_market_allowed` | `MARKET_NOT_ALLOWED` |
| 11 | `rule_order_type_allowed` | `ORDER_TYPE_NOT_ALLOWED` |
| 12 | `rule_action_side_valid` | `INVALID_ORDER` |
| 13 | `rule_nav_available` | `INVALID_ORDER` |
| 14 | `rule_positions_available` | `INVALID_ORDER` |
| 15 | `rule_max_order_notional` | `MAX_ORDER_EXCEEDED` |
| 16 | `rule_max_position` | `MAX_POSITION_EXCEEDED` |
| 17 | `rule_max_market_exposure` | `MAX_MARKET_EXPOSURE_EXCEEDED` |
| 18 | `rule_max_total_exposure` | `MAX_TOTAL_EXPOSURE_EXCEEDED` |
| 19 | `rule_max_leverage` | `MAX_LEVERAGE_EXCEEDED` |
| 20 | `rule_sufficient_collateral` | `INSUFFICIENT_BALANCE` |
| 21 | `rule_daily_loss` | `DAILY_LOSS_LIMIT` |
| 22 | `rule_drawdown` | `DRAWDOWN_LIMIT` |
| 23 | `rule_slippage_within_limit` | `SLIPPAGE_TOO_HIGH` |
| 24 | `rule_cooldown` | `COOLDOWN_ACTIVE` |
| 25 | `rule_close_only` | `CLOSE_ONLY_MODE` |

Rules 15–22 are **skipped for reduce-only and `close`/`reduce` actions** that
strictly decrease risk — those remain available in close-only mode. Rule 25 is
the one that rejects risk-increasing actions when close-only is set.

---

# Tasks

---

### Task 1: Fixed-precision money primitives

**Files:**
- Create: `apps/api/app/v1/money.py`
- Test: `apps/api/app/tests/test_phase3_money.py`

**Interfaces — Produces:**
```python
MONEY_SCALE: int = 18
def q(value: Decimal | int | str) -> Decimal          # quantize to 18dp, ROUND_HALF_EVEN
def qs(value: Decimal) -> str                          # canonical decimal string, no exponent
def parse_money(value: str) -> Decimal                 # strict; rejects nan/inf/exponent
def bps(value: Decimal, basis_points: Decimal) -> Decimal   # value * bps / 10000, quantized
def dsqrt(value: Decimal) -> Decimal                   # deterministic sqrt at 28-digit precision
```

- [ ] **Step 1: Write the failing test**

```python
from decimal import Decimal
import pytest
from app.v1.money import q, qs, parse_money, bps, dsqrt


def test_quantize_is_half_even_at_18dp():
    assert q(Decimal("1.0000000000000000005")) == Decimal("1.000000000000000000")
    assert q(Decimal("1.0000000000000000015")) == Decimal("1.000000000000000002")


def test_canonical_string_has_no_exponent():
    assert qs(q(Decimal("1E-18"))) == "0.000000000000000001"
    assert qs(q(Decimal("1E+20"))) == "100000000000000000000.000000000000000000"


def test_parse_money_rejects_non_finite_and_exponent():
    for bad in ("nan", "inf", "-inf", "1e5", ""):
        with pytest.raises(ValueError):
            parse_money(bad)
    assert parse_money("12.5") == Decimal("12.5")


def test_bps_is_exact():
    assert bps(Decimal("1000"), Decimal("5")) == q(Decimal("0.5"))


def test_dsqrt_is_deterministic_and_quantized():
    first = dsqrt(Decimal("2"))
    assert first == dsqrt(Decimal("2"))
    assert first.as_tuple().exponent == -18
    assert abs(first * first - Decimal(2)) < Decimal("1E-15")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest app/tests/test_phase3_money.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'app.v1.money'`

- [ ] **Step 3: Implement `app/v1/money.py`**

Use `decimal.localcontext()` with `prec=60` for intermediates, `ROUND_HALF_EVEN`
for the final quantize to `Decimal("1E-18")`. `qs` formats with `format(value, "f")`.
`parse_money` rejects any string containing `e`, `E`, `n`, `i` before `Decimal()`.
`dsqrt` runs `Decimal.sqrt()` in a `prec=28` context then quantizes.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest app/tests/test_phase3_money.py -q`
Expected: `5 passed`

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/money.py apps/api/app/tests/test_phase3_money.py
git commit -m "feat(v1): add fixed-precision money primitives for phase 3"
```

---

### Task 2: Phase 3 schema — models and migration

**Files:**
- Modify: `apps/api/app/v1/models.py`
- Create: `apps/api/alembic/versions/20260723_1200_phase3_execution.py`
- Test: `apps/api/app/tests/test_phase3_migration.py`

**Interfaces — Produces:**

New table `vault_risk_state`:
```python
class VaultRiskState(SQLModel, table=True):
    __tablename__ = "vault_risk_state"
    vault_id: int = Field(foreign_key="vaults.id", primary_key=True)
    close_only: bool = False
    close_only_reason: str = ""            # "" | daily_loss | drawdown | disconnected | paused | manual
    close_only_since: datetime | None = None
    requires_manual_reset: bool = False    # drawdown sets this; no automatic clear
    day_boundary_date: str = ""            # ISO date of the current risk day, UTC
    day_start_nav: Decimal = decimal_field("0")
    peak_nav: Decimal = decimal_field("0")
    last_intent_at: datetime | None = None # cooldown anchor
    state_version: int = 0
    updated_at: datetime = Field(default_factory=utcnow)
```

New table `position_funding_accruals`:
```python
class PositionFundingAccrual(SQLModel, table=True):
    __tablename__ = "position_funding_accruals"
    __table_args__ = (Index("uq_funding_position_period", "position_id", "period_key", unique=True),)
    id: int | None = Field(default=None, primary_key=True)
    position_id: int = Field(foreign_key="positions.id", index=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    period_key: str                        # "<market>:<iso-hour>" — idempotency anchor
    funding_rate: Decimal = decimal_field("0")
    position_notional: Decimal = decimal_field("0")
    amount: Decimal = decimal_field("0")   # signed; negative = paid
    created_at: datetime = Field(default_factory=utcnow)
```

Column additions:
- `vaults`: `cash_balance NUMERIC(38,18) NOT NULL DEFAULT 0`
- `trade_intents`: `action VARCHAR NOT NULL DEFAULT 'open'`, and the `side` check
  constraint becomes `side IN ('long','short')`; `status` check gains `'expired'`
- `orders`: `action`, `time_in_force`, `reduce_only`, `client_order_id`,
  `filled_quantity`, `remaining_quantity`, `fees_paid`, `expires_at`,
  `rejection_code`, `sequence`; `status` check gains `'expired'`
- `fills`: `is_maker BOOLEAN NOT NULL DEFAULT 0`, `sequence INTEGER NOT NULL DEFAULT 0`
- `positions`: `fees_paid`, `funding_paid`, `average_exit_price` (nullable),
  `total_bought`, `total_sold`
- `risk_decisions`: `rejected_rule VARCHAR NOT NULL DEFAULT ''`,
  `limit_value NUMERIC(38,18) NULL`, `requested_value NUMERIC(38,18) NULL`,
  `evaluation_ms NUMERIC(38,18) NOT NULL DEFAULT 0`

- [ ] **Step 1: Write the failing test**

```python
def test_phase3_tables_and_columns_exist(engine):
    inspector = sqlalchemy.inspect(engine)
    assert "vault_risk_state" in inspector.get_table_names()
    assert "position_funding_accruals" in inspector.get_table_names()
    order_columns = {c["name"] for c in inspector.get_columns("orders")}
    assert {"action", "time_in_force", "reduce_only", "filled_quantity",
            "remaining_quantity", "fees_paid", "expires_at",
            "rejection_code", "sequence"} <= order_columns
    assert "cash_balance" in {c["name"] for c in inspector.get_columns("vaults")}


def test_order_status_accepts_expired(session, seeded_order_kwargs):
    order = Order(**seeded_order_kwargs, status="expired")
    session.add(order)
    session.commit()   # must not raise a CHECK violation


def test_migration_round_trips(alembic_config):
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "-1")
    command.upgrade(alembic_config, "head")
```

- [ ] **Step 2: Run to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest app/tests/test_phase3_migration.py -q`
Expected: FAIL on missing tables.

- [ ] **Step 3: Add the models, then autogenerate and hand-correct the migration**

CHECK constraints on SQLite require `batch_alter_table`. Use
`op.batch_alter_table("orders", recreate="auto")` for the status constraint
change; PostgreSQL takes the same path safely.

- [ ] **Step 4: Run migration + model tests**

Run:
```bash
.venv/Scripts/python.exe -m pytest app/tests/test_phase3_migration.py app/tests/test_v1_migration.py app/tests/test_v2_migration.py -q
```
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/models.py apps/api/alembic/versions/20260723_1200_phase3_execution.py apps/api/app/tests/test_phase3_migration.py
git commit -m "feat(v1): add phase 3 execution and risk-state schema"
```

---

### Task 3: Liquidity, slippage and fee model

**Files:**
- Create: `apps/api/app/v1/execution/__init__.py`, `apps/api/app/v1/execution/model.py`
- Create: `docs/v1/execution-model.md`
- Test: `apps/api/app/tests/test_phase3_execution_model.py`

**Interfaces — Consumes:** `money.q`, `money.bps`, `money.dsqrt` (Task 1).
**Produces:**
```python
@dataclass(frozen=True)
class BookQuote:
    bid: Decimal; ask: Decimal; mark: Decimal; recent_volume: Decimal; synthetic: bool

@dataclass(frozen=True)
class PriceQuote:
    reference_price: Decimal; fill_price: Decimal; slippage_bps: Decimal
    fillable_quantity: Decimal; fee: Decimal; is_maker: bool

def synthesize_book(mark: Decimal, bid: Decimal | None, ask: Decimal | None,
                    recent_volume: Decimal) -> BookQuote
def slippage_bps(order_notional: Decimal, recent_volume: Decimal) -> Decimal
def price_market_order(book: BookQuote, *, is_buy: bool, quantity: Decimal) -> PriceQuote
def price_limit_order(book: BookQuote, *, is_buy: bool, quantity: Decimal,
                      limit_price: Decimal) -> PriceQuote | None   # None = does not cross
```

- [ ] **Step 1: Write failing tests** covering: synthetic spread when book is
  `null`; buy starts from ask and sells from bid; slippage rises with size and
  caps at 500 bps; zero volume ⇒ cap; fee is additive and taker for market;
  limit that does not cross returns `None`; crossing limit fills at the better
  of limit and book; identical inputs ⇒ identical outputs (determinism).

```python
def test_buy_starts_from_ask_and_adds_slippage():
    book = BookQuote(bid=Decimal("99"), ask=Decimal("101"), mark=Decimal("100"),
                     recent_volume=Decimal("10000000"), synthetic=False)
    quote = price_market_order(book, is_buy=True, quantity=Decimal("1"))
    assert quote.reference_price == Decimal("101")
    assert quote.fill_price > Decimal("101")
    assert quote.fee > 0 and quote.is_maker is False


def test_limit_that_does_not_cross_does_not_fill():
    book = BookQuote(bid=Decimal("99"), ask=Decimal("101"), mark=Decimal("100"),
                     recent_volume=Decimal("10000000"), synthetic=False)
    assert price_limit_order(book, is_buy=True, quantity=Decimal("1"),
                             limit_price=Decimal("90")) is None


def test_slippage_caps_at_model_maximum():
    assert slippage_bps(Decimal("1000000"), Decimal("1")) == MAX_MODEL_SLIPPAGE_BPS
```

- [ ] **Step 2: Run to verify failure.** Expected: `ModuleNotFoundError`.
- [ ] **Step 3: Implement `model.py`** exactly per the normative section above.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Write `docs/v1/execution-model.md`** — copy the normative section
  verbatim plus a worked example.
- [ ] **Step 6: Commit**

```bash
git add apps/api/app/v1/execution docs/v1/execution-model.md apps/api/app/tests/test_phase3_execution_model.py
git commit -m "feat(v1): add deterministic V1 liquidity and slippage model"
```

---

### Task 4: Execution adapter interface, paper and shadow adapters

**Files:**
- Create: `apps/api/app/v1/execution/interface.py`, `paper.py`, `shadow.py`
- Test: `apps/api/app/tests/test_phase3_execution_adapter.py`

**Interfaces — Consumes:** Task 3 pricing. **Produces:**
```python
class ExecutionAdapter(Protocol):
    venue: str
    def get_balance(self, vault_id: int) -> Balance: ...
    def get_positions(self, vault_id: int) -> list[Position]: ...
    def submit_order(self, request: OrderRequest) -> OrderResult: ...
    def cancel_order(self, order_id: int) -> OrderResult: ...
    def get_order(self, order_id: int) -> OrderResult: ...
    def get_fills(self, order_id: int) -> list[FillResult]: ...
    def close_position(self, vault_id: int, market: str) -> OrderResult: ...

def adapter_for(session: Session, vault: Vault) -> ExecutionAdapter
```
`adapter_for` returns `PaperExecutionAdapter` for `mode == "paper"` and
`ShadowExecutionAdapter` for `mode == "shadow"`, and **raises**
`V1Error(409, EXECUTION_DISABLED)` for any other mode. There is no live branch.

- [ ] **Step 1: Write failing tests** — the registry raises for
  `mode="restricted_live"`; the paper adapter round-trips submit → get_order →
  get_fills; the shadow adapter writes `venue="shadow"` rows and leaves
  `Vault.cash_balance` and all `Position` rows untouched.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.** `ShadowExecutionAdapter` subclasses the paper
  pricing path but writes to orders/fills only, never to positions or vault cash.
- [ ] **Step 4: Run tests.**
- [ ] **Step 5: Add a release-gate test** asserting the module namespace contains
  no symbol matching `(?i)(real|live)_?execution_?adapter`.
- [ ] **Step 6: Commit**

```bash
git commit -am "feat(v1): add execution adapter interface with paper and shadow adapters"
```

---

### Task 5: Position accounting

**Files:**
- Create: `apps/api/app/v1/accounting.py`
- Test: `apps/api/app/tests/test_phase3_accounting.py`

**Interfaces — Produces:**
```python
@dataclass(frozen=True)
class PositionDelta:
    quantity: Decimal; entry_price: Decimal; realized_pnl: Decimal
    fees_paid: Decimal; closed: bool; reversed_: bool

def apply_fill(position: Position | None, *, side: str, quantity: Decimal,
               price: Decimal, fee: Decimal, allow_reversal: bool = False) -> PositionDelta
def unrealized_pnl(position: Position, mark_price: Decimal) -> Decimal
def mark_to_market(position: Position, mark_price: Decimal) -> None
def assert_invariants(position: Position) -> None
```

Invariants asserted: quantity ≥ 0; `status == "closed"` ⟺ quantity == 0;
entry price > 0 while open; notional == quantity × mark; realized PnL is
monotone in the sense that a close never silently discards accumulated PnL.

- [ ] **Step 1: Write failing tests** for all eight lifecycle transitions in the
  spec plus weighted-average entry, realized PnL on partial reduce, unrealized
  PnL sign for long and short, fee accumulation, and that a reversal without
  `allow_reversal=True` raises.

```python
def test_weighted_average_entry_on_increase():
    position = Position(market="BTC-PERP", side="long", quantity=Decimal("1"),
                        entry_price=Decimal("100"), vault_id=1, agent_id=1)
    delta = apply_fill(position, side="long", quantity=Decimal("1"),
                       price=Decimal("200"), fee=Decimal("0"))
    assert delta.entry_price == q(Decimal("150"))
    assert delta.quantity == q(Decimal("2"))


def test_reduce_long_realizes_pnl_pro_rata():
    position = Position(market="BTC-PERP", side="long", quantity=Decimal("2"),
                        entry_price=Decimal("100"), vault_id=1, agent_id=1)
    delta = apply_fill(position, side="short", quantity=Decimal("1"),
                       price=Decimal("150"), fee=Decimal("1"))
    assert delta.realized_pnl == q(Decimal("49"))    # 50 gain - 1 fee
    assert delta.quantity == q(Decimal("1"))
    assert delta.entry_price == q(Decimal("100"))    # unchanged by a reduce


def test_reversal_requires_explicit_opt_in():
    position = Position(market="BTC-PERP", side="long", quantity=Decimal("1"),
                        entry_price=Decimal("100"), vault_id=1, agent_id=1)
    with pytest.raises(V1Error):
        apply_fill(position, side="short", quantity=Decimal("3"),
                   price=Decimal("100"), fee=Decimal("0"))
```

- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add fixed-precision position accounting"
```

---

### Task 6: Order and fill lifecycle store

**Files:**
- Create: `apps/api/app/v1/orders.py`
- Test: `apps/api/app/tests/test_phase3_orders.py`

**Interfaces — Produces:**
```python
ORDER_STATUSES = ("pending","submitted","partially_filled","filled",
                  "cancelled","rejected","failed","expired")
TERMINAL_STATUSES = frozenset({"filled","cancelled","rejected","failed","expired"})

def create_order(session, *, intent: TradeIntent, venue: str, **fields) -> Order
def record_fill(session, order: Order, *, venue_fill_id: str, quantity, price,
                fee, is_maker: bool, filled_at: datetime, sequence: int) -> Fill | None
def transition(session, order: Order, new_status: str) -> None
```
`record_fill` returns `None` (no-op, no error) when `venue_fill_id` already
exists for the order — duplicate fills are rejected idempotently, not fatally.
`transition` raises `V1Error(409, VALIDATION_ERROR)` on any transition out of a
terminal status. Out-of-order fills are handled by `sequence`: a fill with a
sequence lower than the order's high-water mark is applied to quantities but
never regresses `status`.

- [ ] **Step 1: Write failing tests** — every legal transition; terminal edit
  rejected; duplicate `venue_fill_id` is a no-op returning `None`; out-of-order
  sequence does not regress `filled` back to `partially_filled`; a fill that
  completes the quantity flips status to `filled` and stamps `completed_at`.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add order and fill lifecycle store"
```

---

### Task 7: Batched risk context loader

**Files:**
- Create: `apps/api/app/v1/risk/__init__.py`, `apps/api/app/v1/risk/context.py`
- Test: `apps/api/app/tests/test_phase3_risk_context.py`

**Interfaces — Produces:**
```python
@dataclass(frozen=True)
class RiskContext:
    principal: RuntimePrincipal
    deployment: AgentDeployment
    agent: StrategyAgent
    vault: Vault
    limits: VaultRiskLimits
    state: VaultRiskState
    nav: Decimal
    cash_balance: Decimal
    positions: dict[str, Position]        # keyed by market
    market: BookQuote
    market_freshness_seconds: int
    market_is_stale: bool
    day_start_nav: Decimal
    peak_nav: Decimal
    recent_order_count: int               # in the trailing 60 s, for RATE_LIMIT
    last_intent_at: datetime | None

def load_risk_context(session, principal, request) -> RiskContext
```

`load_risk_context` performs **exactly three** database round trips: one joined
projection (agent + deployment + vault + limits + risk state + latest NAV
snapshot), one positions query, and one recent-order count. Market data comes
from the already-shared normalized cache snapshot — no provider call.

- [ ] **Step 1: Write a failing test that counts queries.**

```python
def test_context_load_is_not_n_plus_one(session, principal, request_payload):
    with count_queries(session) as counter:
        load_risk_context(session, principal, request_payload)
    assert counter.total <= 3, counter.statements
```
(`count_queries` is a new fixture in `conftest.py` using SQLAlchemy's
`before_cursor_execute` event.)

- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add batched risk context loader"
```

---

### Task 8: The 25 risk rules

**Files:**
- Create: `apps/api/app/v1/risk/codes.py`, `apps/api/app/v1/risk/rules.py`
- Test: `apps/api/app/tests/test_phase3_risk_rules.py`

**Interfaces — Consumes:** `RiskContext` (Task 7), `execution.model.slippage_bps` (Task 3).
**Produces:**
```python
@dataclass(frozen=True)
class RuleResult:
    passed: bool
    code: RiskRejectionCode | None = None
    message: str = ""
    limit_value: Decimal | None = None
    requested_value: Decimal | None = None

Rule = Callable[[RiskContext, IntentPlan], RuleResult]
RULES: tuple[tuple[str, Rule], ...]        # ordered exactly as the table above
PASS = RuleResult(passed=True)
```
Every rule is a pure function of `(context, plan)` — no session, no clock reads
beyond `context.now`. `IntentPlan` is the normalized, sized intent produced by
Task 11 (`market`, `action`, `side`, `order_type`, `quantity`, `notional`,
`limit_price`, `reduce_only`, `time_in_force`, `is_risk_increasing`, `now`).

- [ ] **Step 1: Write one failing test per rule (25 tests minimum),** each
  asserting both the passing and rejecting branch and the exact code.

```python
def test_rule_max_leverage_rejects_above_limit(context_factory):
    context = context_factory(nav=Decimal("1000"), limits__max_leverage=Decimal("2"))
    plan = plan_factory(notional=Decimal("2500"), action="open")
    result = rule_max_leverage(context, plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_LEVERAGE_EXCEEDED
    assert result.limit_value == q(Decimal("2"))


def test_reduce_only_close_skips_exposure_rules(context_factory):
    context = context_factory(state__close_only=True)
    plan = plan_factory(action="close", reduce_only=True, is_risk_increasing=False)
    assert rule_close_only(context, plan) == PASS
    assert rule_max_total_exposure(context, plan) == PASS
```

- [ ] **Step 2–4: Red, implement, green.** Expected: `25+ passed`.
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add deterministic risk rules with stable rejection codes"
```

---

### Task 9: Risk engine — ordering, persistence, timing

**Files:**
- Create: `apps/api/app/v1/risk/engine.py`, `apps/api/app/v1/metrics_timing.py`
- Test: `apps/api/app/tests/test_phase3_risk_engine.py`

**Interfaces — Produces:**
```python
@dataclass(frozen=True)
class RiskEvaluation:
    approved: bool
    code: RiskRejectionCode | None
    message: str
    limit_value: Decimal | None
    requested_value: Decimal | None
    rejected_rule: str
    rules_evaluated: list[dict]        # [{"rule": name, "passed": bool, "ms": "0.31"}]
    evaluation_ms: Decimal

def evaluate(context: RiskContext, plan: IntentPlan) -> RiskEvaluation
def persist_decision(session, intent: TradeIntent, evaluation: RiskEvaluation) -> RiskDecision
```

- [ ] **Step 1: Write failing tests** — rules run in exactly the documented
  order (assert the recorded `rules_evaluated` name sequence); evaluation stops
  at the first rejection; a `RiskDecision` row is persisted for approval *and*
  rejection; per-rule timings are recorded; two identical contexts produce
  identical evaluations (determinism).
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add ordered risk engine with persisted decisions and timing"
```

---

### Task 10: Risk state transitions

**Files:**
- Create: `apps/api/app/v1/risk/state.py`
- Test: `apps/api/app/tests/test_phase3_risk_state.py`

**Interfaces — Produces:**
```python
def ensure_risk_state(session, vault: Vault) -> VaultRiskState
def roll_risk_day(session, state: VaultRiskState, nav: Decimal, now: datetime) -> None
def enter_close_only(session, state: VaultRiskState, *, reason: str,
                     requires_manual_reset: bool, agent_id: int,
                     deployment_id: int) -> None
def on_daily_loss_breached(session, context: RiskContext) -> None
def on_drawdown_breached(session, context: RiskContext) -> None
def on_runtime_disconnected(session, deployment: AgentDeployment) -> None
def clear_close_only(session, state: VaultRiskState, *, actor: str) -> None
```

Behavioral contract:
- **Daily loss:** sets `close_only=True`, `close_only_reason="daily_loss"`,
  `requires_manual_reset=False`, emits `runtime.risk.daily_loss` at `warning`.
  Cleared automatically by `roll_risk_day` at the next UTC day boundary.
- **Drawdown:** sets `close_only=True`, `close_only_reason="drawdown"`,
  `requires_manual_reset=True`, emits `runtime.risk.drawdown` at `critical`.
  `roll_risk_day` must **not** clear it; only `clear_close_only` can, and it
  raises unless the actor is the vault owner or holds the risk-admin permission.
- **Disconnect:** cancels every non-terminal simulated order for the vault,
  sets close-only with `reason="disconnected"`, **preserves all positions**, and
  emits `runtime.risk.disconnected`. A test asserts position rows are byte-identical
  before and after.
- **Pause:** rejects `open`/`increase`; `reduce`/`close` with `reduce_only` stay
  available.

- [ ] **Step 1: Write failing tests** for each of the four transitions plus:
  drawdown survives a day roll; daily loss does not; disconnect never closes a
  position; `clear_close_only` refuses an unauthorized actor.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add risk state transitions for loss, drawdown, disconnect and pause"
```

---

### Task 11: Trade-intent orchestration and endpoints

**Files:**
- Create: `apps/api/app/v1/trade_intents.py`, `apps/api/app/v1/events.py`
- Modify: `apps/api/app/v1/schemas.py`, `runtime_routes.py`, `runtime_telemetry.py`
- Test: `apps/api/app/tests/test_phase3_trade_intents.py`

**Schema changes (`schemas.py`):**
```python
class TradeIntentRequest(_RuntimeWriteRequest):
    client_intent_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    market: str = Field(min_length=1, max_length=120)
    action: Literal["open", "increase", "reduce", "close"]
    side: Literal["long", "short"]
    order_type: Literal["market", "limit"] = "market"
    notional_usd: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    limit_price: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    reduce_only: bool = False
    time_in_force: Literal["gtc", "ioc", "fok"] = "gtc"
    reason: str = Field(default="", max_length=2000)
    confidence: Decimal | None = Field(default=None, ge=0, le=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    readiness_run_id: int | None = Field(default=None, ge=1)
```
Model validator: **exactly one** of `notional_usd` / `quantity`; `limit_price`
required iff `order_type == "limit"`; `close` must not carry a sizing method;
`reduce`/`close` force `reduce_only=True`.

```python
class TradeIntentOut(BaseModel):
    id: int
    client_intent_id: str
    status: str
    action: str
    side: str
    market: str
    risk_decision: RiskDecisionOut
    order_id: int | None
    order_status: str | None
    created_at: datetime

class RiskDecisionOut(BaseModel):
    decision: Literal["approved", "rejected"]
    reason_code: str
    message: str
    limit_value: str | None
    requested_value: str | None
    evaluated_at: datetime
```

**Endpoints:**
- `POST /v1/runtime/trade-intents` → `201 TradeIntentOut` on approval;
  `422 TradeIntentOut`-shaped `V1Error` detail on rejection carrying
  `reason_code`, `message`, `limit_value`, `requested_value`.
- `GET /v1/runtime/trade-intents/{intent_id}` → `TradeIntentOut`, scoped to the
  authenticated deployment; `404` for another tenant's id (never `403`, which
  would confirm existence).
- `GET /v1/runtime/orders/{order_id}` → `OrderOut`, same scoping.

**Orchestration order in `submit_trade_intent`:**
1. Preclassify idempotency (Phase 2 helper, unchanged).
2. Payload size + schema validation → `IntentPlan`.
3. Claim idempotency durably.
4. Persist `TradeIntent` with `status="validating"`, emit `runtime.intent.received`.
5. `load_risk_context` → `evaluate` → `persist_decision`.
6. On rejection: intent `status="rejected"`, emit `runtime.risk.rejected`,
   run any triggered state transition, complete idempotency with the rejection
   body, commit, raise the typed error.
7. On approval: emit `runtime.risk.approved`, `adapter_for(vault).submit_order`,
   persist order + fills, apply accounting, emit
   `runtime.order.submitted` / `runtime.order.fill` / `runtime.position.*`.
8. Complete idempotency with the final response body, commit once.

- [ ] **Step 1: Write failing tests** — approved intent returns an order id;
  rejected intent returns the stable code plus limit and requested values;
  a duplicate `Idempotency-Key` with the same payload replays the original
  response and creates **exactly one** order; a duplicate key with a different
  payload is `409 IDEMPOTENCY_CONFLICT`; `close` with a sizing method is `422`;
  a rejected intent still persists a `RiskDecision`.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Add the AST release gate** — a test that scans `app/` for any
  construction of `Order(` outside `app/v1/orders.py` and `app/v1/execution/`
  and fails if found, proving no path bypasses the engine.
- [ ] **Step 6: Commit**

```bash
git commit -am "feat(v1): wire trade intents through risk engine to paper execution"
```

---

### Task 12: Runtime lifecycle events and SSE

**Files:**
- Modify: `apps/api/app/v1/events.py`, `apps/api/app/v1/sse.py`
- Test: `apps/api/app/tests/test_phase3_events.py`

**Event types (all prefixed `runtime.`, so the existing SSE filter carries them):**
```
runtime.intent.received     runtime.risk.approved       runtime.risk.rejected
runtime.order.submitted     runtime.order.partial_fill  runtime.order.fill
runtime.position.opened     runtime.position.changed    runtime.position.closed
runtime.execution.failed    runtime.risk.daily_loss     runtime.risk.drawdown
runtime.risk.disconnected   runtime.risk.close_only
```

- [ ] **Step 1: Write a failing integration test** that opens the SSE stream
  with a minted ticket, submits an approved intent, and asserts the ordered
  arrival of `runtime.intent.received`, `runtime.risk.approved`,
  `runtime.order.submitted`, `runtime.order.fill`, `runtime.position.opened`.
- [ ] **Step 2: Assert payload redaction** — an intent whose `reason` contains a
  Purp key emits `[REDACTED]` on the stream.
- [ ] **Step 3–4: Implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): emit and stream trade lifecycle runtime events"
```

---

### Task 13: Owner workspace read endpoints

**Files:**
- Modify: `apps/api/app/v1/routes.py`, `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase3_owner_reads.py`

**Endpoints** (wallet-authenticated owner, all paginated, all excluding
readiness-test rows via `public_trade_intents_statement`):
```
GET /v1/agents/{agent_id}/trade-intents?limit&cursor
GET /v1/agents/{agent_id}/risk-decisions?limit&cursor
GET /v1/agents/{agent_id}/orders?limit&cursor&status
GET /v1/agents/{agent_id}/fills?limit&cursor
GET /v1/agents/{agent_id}/positions
GET /v1/agents/{agent_id}/risk-state
```
`GET /positions` responses carry `Cache-Control: public, max-age=5` — the only
cacheable read, and only because positions are already public performance data.

- [ ] **Step 1: Write failing tests** — a non-owner gets `404`; readiness-test
  intents never appear; pagination is stable under concurrent inserts (cursor is
  `id`, not offset); `risk-state` reports close-only reason and manual-reset flag.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add owner workspace reads for intents, orders and positions"
```

---

### Task 14: Background jobs

**Files:**
- Create: `apps/api/app/jobs/paper_engine.py`
- Modify: `apps/api/app/jobs/runtime_health.py` (call `on_runtime_disconnected`)
- Test: `apps/api/app/tests/test_phase3_jobs.py`

**Interfaces — Produces:**
```python
def update_mark_prices(session, *, now: datetime) -> int
def evaluate_pending_limit_orders(session, *, now: datetime) -> int
def accrue_funding(session, *, now: datetime) -> int
def expire_orders(session, *, now: datetime) -> int
def run_consistency_checks(session) -> list[str]
def run_paper_engine_cycle(session, *, now: datetime) -> dict[str, int]
```

Every job is idempotent and multi-worker safe:
- `accrue_funding` keys on `PositionFundingAccrual.period_key` (`"<market>:<iso-hour>"`)
  with a unique index — a second run in the same hour inserts nothing.
- `evaluate_pending_limit_orders` selects with `FOR UPDATE SKIP LOCKED` on
  PostgreSQL and falls back to an optimistic `sequence` guard on SQLite.
- `expire_orders` only transitions rows whose `expires_at <= now` **and** whose
  status is non-terminal.
- `run_consistency_checks` returns human-readable findings for: position
  quantity vs. summed fills, vault cash vs. summed fill notionals and fees,
  orders with `filled_quantity > quantity`, and open positions on a closed vault.
  It reports; it never silently repairs.

- [ ] **Step 1: Write failing tests** — each job run twice produces the same
  end state ("job runs twice" failure test); funding for the same hour accrues
  once; a `gtc` limit that crosses fills on the job; an expired `gtc` becomes
  `expired`; consistency checks detect a deliberately corrupted position.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(v1): add idempotent paper engine background jobs"
```

---

### Task 15: Integration, failure and performance tests

**Files:**
- Create: `apps/api/app/tests/test_phase3_integration.py`,
  `test_phase3_failures.py`, `test_phase3_performance.py`

**Integration matrix:** intent→fill; rejected intent; duplicate concurrent
intent (two threads, one order); runtime disconnect; pause; limit order;
funding; position close; SSE delivery.

**Failure matrix:** market-data outage → `STALE_MARKET_DATA` and no order;
backend restart mid-flight → idempotency replay returns the original response;
job runs twice → identical state; out-of-order fill → no status regression;
duplicate fill → single application; database transaction failure → no partial
order/position write; timeout after acceptance → replay returns the accepted
result rather than double-executing.

**Performance:** assert p95 of `RiskEvaluation.evaluation_ms` over 200 runs is
below the documented target of **25 ms** excluding external data fetch, and that
`load_risk_context` issues ≤ 3 queries.

```python
def test_concurrent_duplicate_intents_create_exactly_one_order(client, headers, payload):
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(
            lambda _: client.post("/v1/runtime/trade-intents", json=payload, headers=headers),
            range(8),
        ))
    created = [r for r in responses if r.status_code == 201]
    assert len(created) == 1
    assert session.exec(select(func.count()).select_from(Order)).one() == 1
```

- [ ] **Step 1–4: Write, red, implement fixes, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "test(v1): add phase 3 integration, failure and performance suites"
```

---

### Task 16: Contract regeneration and documentation

**Files:**
- Modify: `openapi/openapi.json` (regenerated), `docs/v1/runtime-protocol.md`,
  `docs/v1/api-contract.md`, `docs/v1/domain-model.md`, `docs/v1/database.md`

- [ ] **Step 1: Regenerate OpenAPI**

```bash
.venv/Scripts/python.exe scripts/export_openapi.py --write
```

- [ ] **Step 2: Verify the contract check passes**

```bash
.venv/Scripts/python.exe -m pytest app/tests/test_openapi_contract.py -q
```

- [ ] **Step 3: Update the protocol doc** — bump to Phase 3, replace the
  "Execution boundary" section (intents now execute in paper), document the 21
  rejection codes, the rule order, the new endpoints, and protocol `3.0`.
- [ ] **Step 4: Record the new SHA-256 and byte size** of `openapi.json` for the
  cross-repo pin.
- [ ] **Step 5: Commit**

```bash
git commit -am "docs(v1): regenerate phase 3 contract and update protocol docs"
```

---

### Task 17: Agent kit — protocol regeneration

**Files:** `packages/protocol/src/**`, `.github/workflows/*` pin

- [ ] **Step 1: Repin the backend commit** in the protocol generation workflow.
- [ ] **Step 2: Regenerate**

```bash
npm run protocol:generate --workspace @purp/protocol
```

- [ ] **Step 3: Verify**

```bash
npm run protocol:check --workspace @purp/protocol && npm run build
```

- [ ] **Step 4: Commit**

```bash
git commit -am "chore(protocol): regenerate against phase 3 backend contract"
```

---

### Task 18: SDK — typed trade intents, risk errors, lookups

**Files:**
- Modify: `packages/sdk-typescript/src/client.ts`, `errors.ts`, `types.ts`, `version.ts`
- Test: `packages/sdk-typescript/test/trade-intents.test.ts`

**Interfaces — Produces:**
```ts
export class RiskRejectedError extends PurpError {
  readonly reasonCode: RiskRejectionCode;
  readonly limitValue: string | null;
  readonly requestedValue: string | null;
}
export class DuplicateIntentError extends PurpError {
  readonly existingIntentId: number;
}

// on PurpRuntimeClient
submitTradeIntent(input: TradeIntentInput, options?: MutationOptions): Promise<TradeIntentResult>
getTradeIntent(intentId: number, options?: RequestOptions): Promise<TradeIntentResult>
getOrder(orderId: number, options?: RequestOptions): Promise<OrderResult>
getPositions(options?: RequestOptions): Promise<PositionResult[]>
```
`MutationOptions` gains `signal?: AbortSignal`. **POST requests must never be
automatically retried** — a test asserts that a 503 on a POST rejects rather
than retrying, while a 503 on a GET retries.

- [ ] **Step 1: Write failing tests** — a 422 risk rejection throws
  `RiskRejectedError` with the parsed code and limits; a 409 duplicate throws
  `DuplicateIntentError` carrying the existing id; an aborted request rejects
  with `AbortError` and issues no retry; a POST is never retried; version is `0.3.0`.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Bump `package.json` versions to `0.3.0` for sdk, cli, protocol, starter.**
- [ ] **Step 6: Verify packaging**

```bash
npm run build && npm run pack:verify && npm test
```

- [ ] **Step 7: Commit**

```bash
git commit -am "feat(sdk): add typed trade intents, risk errors and order lookup"
```

---

### Task 19: Sample agent

**Files:** `examples/basic-agent/src/**`
- Test: `examples/basic-agent/test/agent.test.ts`

Behavior required: fetch context before the first submit; filter markets against
`context.allowedMarkets`; size against `context.riskLimits.maxOrderNotional`;
catch `RiskRejectedError` and log a structured decision instead of crashing;
back off after a rejection (no repeated identical intent within the cooldown);
record every decision through `submitDecision`; and shut down cleanly on
`SIGINT`/`SIGTERM`, aborting in-flight GETs and waiting for in-flight POSTs.

- [ ] **Step 1: Write failing tests** against a mock server — the agent survives
  a `DAILY_LOSS_LIMIT` rejection; it does not resubmit the same
  `client_intent_id`; it stops opening after `close_only` appears in context;
  it exits 0 on `SIGTERM` with no unhandled rejection.
- [ ] **Step 2–4: Red, implement, green.**
- [ ] **Step 5: Commit**

```bash
git commit -am "feat(sample): make the sample agent risk-aware and shutdown-safe"
```

---

### Task 20: Developer workspace

**Files:**
- Regenerate: `lib/generated/**`
- Create: `components/v1/trading-panel.tsx`, `components/v1/risk-banner.tsx`
- Modify: `components/v1/agent-workspace.tsx`
- Test: `components/v1/trading-panel.test.tsx`, `components/v1/risk-banner.test.tsx`,
  `e2e/trading.spec.ts`

Required surface: trade-intent list, risk-decision list, order list, fill list,
position list, rejection-reason display, live runtime event stream, paper-mode
label, and close-only / daily-loss / drawdown warning banners.

**Copy rule (enforced by test):** the agent's `reason` field is always rendered
under an explicit "Agent's stated reason (unverified)" label and never presented
as fact. A test asserts the label is present wherever `reason` is rendered.

- [ ] **Step 1: Regenerate the client**

```bash
npm run api:generate && npm run api:check
```

- [ ] **Step 2: Write failing component tests** — rejection codes render their
  human message plus the limit; close-only shows the banner with its reason;
  drawdown shows a critical banner stating manual review is required; the
  unverified-reason label is present; the paper-mode label is always visible.
- [ ] **Step 3–4: Implement, green.**
- [ ] **Step 5: Verify the whole frontend**

```bash
npm run api:check && npx tsc --noEmit && npm test && npx playwright test && npm run build
```

- [ ] **Step 6: Commit**

```bash
git commit -am "feat(workspace): add trading panel, risk banners and lifecycle stream"
```

---

## Final verification gate

Run all three repositories clean, in this order, and record the output:

```bash
# purp
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe scripts/export_openapi.py --check
.venv/Scripts/python.exe -m alembic upgrade head

# purp-agent-kit
npm run build && npm test && npm run pack:verify && npm run protocol:check

# purp-app
npm run api:check && npx tsc --noEmit && npm test && npx playwright test && npm run build
```

Acceptance is met only when all thirteen Phase 3 criteria have a named passing
test. Record the evidence in `docs/v1/phase3-verification.md` alongside — never
replacing — the Phase 2 record.
