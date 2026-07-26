# Phase 4 — Paper Vaults, Investor Shares, NAV and Performance Fees

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the complete paper-investor accounting loop — paper USDC balance → vault deposit → shares minted → agent trading changes NAV → share price changes → investor portfolio changes → withdrawal → shares burned — plus simulated developer performance fees gated on a high-water mark.

**Architecture:** A new `app/v1/vaults/` package owns investor accounting. `nav.py` is the single deterministic NAV calculation path (versioned, with an explicit *unavailable* state); `shares.py` is pure share math with documented rounding; `deposits.py`/`withdrawals.py` orchestrate the two transactional flows over the existing `vault_transactions` ledger under row locks; `fees.py` is the high-water-mark fee engine whose accruals are deducted inside NAV so settlement never moves the share price; `invariants.py` re-derives every balance from the ledger and raises critical alerts on mismatch. Paper USDC lives in a new ledger-backed `paper_balances` store, never in Redis, never client-controlled. Investor and developer-earnings reads are new routers; background work extends the Phase 3 idempotent job-cycle pattern.

**Tech Stack:** FastAPI + SQLModel + SQLAlchemy 2 + Alembic, `Decimal` fixed precision via the existing `app/v1/money.py`, pytest. Backend only — no SDK or frontend work is required by this phase beyond regenerating the committed OpenAPI contract.

## Global Constraints

- **PostgreSQL ledger records are authoritative. Redis is never authoritative for balances.** No balance may be served from or written to Redis.
- **Fixed-precision decimals everywhere.** `Numeric(38, 18)` storage, decimal-string transport, all arithmetic through `app/v1/money.py` helpers. Never `float`, never a bare `Decimal` operator on a financial value.
- **Completed ledger records are never edited. Corrections are compensating entries.** `vault_transactions`, `paper_balance_entries` and `fee_accruals` rows in a terminal status are append-only history.
- **Deposits and withdrawals must not count as investment return.** All return metrics derive from the share-price series, which flows cannot move.
- **Investor ownership is shares, not a stored percentage.**
- **Performance fees are never charged per trade** and apply only to net-new profit above the previously settled high-water mark.
- **Real money remains disabled.** `execution_mode` CHECK (`paper|shadow`) stays untouched; `restricted_live`/`public_live` feature flags stay off; no live-fund code path is added.
- **Every state-changing endpoint requires an `Idempotency-Key`** header (existing `_idempotency_key` dependency) and is idempotent under retry and under concurrent duplicates.
- Migrations are reversible and pass on both SQLite and PostgreSQL 16.
- OpenAPI is the single generation root. Regenerate `openapi/openapi.json`, never hand-edit; the drift test must pass.
- Runtime protocol stays `3.0` — Phase 4 endpoints are investor/owner HTTP APIs, not runtime protocol surface.
- Nothing is pushed, published, deployed, merged, or tagged.

---

## File Structure

### purp (backend) — all work happens in `apps/api`

| File | Responsibility |
|---|---|
| `alembic/versions/20260724_1200_phase4_vault_accounting.py` | One reversible migration for all Phase 4 schema |
| `app/v1/models.py` (modify) | `PaperBalance`, `PaperBalanceEntry`, `ReconciliationAlert`; new columns on `NavSnapshot` and `FeeAccrual` |
| `app/v1/money.py` (modify) | Add `q_down` (ROUND_DOWN quantize) |
| `app/v1/errors.py` (modify) | Phase 4 error codes |
| `app/v1/vaults/__init__.py` (create) | Package exports |
| `app/v1/vaults/shares.py` (create) | Pure share math: price, mint, burn, rounding, edge states |
| `app/v1/vaults/paper_balances.py` (create) | Ledger-backed paper USDC store: grant, debit, credit |
| `app/v1/vaults/nav.py` (create) | The one NAV calculation path + snapshot recording |
| `app/v1/vaults/fees.py` (create) | High-water-mark fee engine: accrual, settlement, reversal |
| `app/v1/vaults/deposits.py` (create) | Deposit quote + transactional deposit |
| `app/v1/vaults/withdrawals.py` (create) | Withdrawal quote + transactional withdrawal |
| `app/v1/vaults/invariants.py` (create) | Ledger-derived invariant checks + critical alerts |
| `app/v1/vaults/returns.py` (create) | Return/risk metrics from the share-price series |
| `app/v1/vaults/portfolio.py` (create) | Investor portfolio/activity read services |
| `app/v1/vaults/earnings.py` (create) | Developer earnings read services |
| `app/v1/investor_routes.py` (create) | Investor + vault-public router (`/v1/portfolio`, `/v1/vaults/{id}/…`) |
| `app/v1/routes.py` (modify) | Owner earnings endpoints, admin grant/diagnostic/settlement endpoints |
| `app/v1/schemas.py` (modify) | Phase 4 request/response models |
| `app/jobs/vault_accounting.py` (create) | Idempotent snapshot / aggregation / fee / invariant jobs |
| `app/jobs/paper_engine.py` (modify) | `_vault_baseline` learns fee/adjustment transaction types; NAV snapshot hooks after fill/funding |
| `app/v1/execution/paper.py` (modify) | NAV snapshot hook after fill settlement / position close |
| `app/v1/owner_close.py` (modify) | NAV snapshot hook after owner-side close |
| `app/main.py` (modify) | Mount `investor_routes.router` |
| `app/config.py` (modify) | Phase 4 settings (initial paper balance, tolerances, intervals, fee defaults) |
| `docs/v1/vault-accounting.md` (create) | Normative accounting, rounding and fee documentation |
| `docs/v1/phase4-verification.md` (create) | Acceptance evidence |
| `app/tests/test_phase4_*.py` (create) | Unit, scenario, concurrency, job and performance suites |
| `openapi/openapi.json` (regenerate) | Committed contract including Phase 4 endpoints |

---

## Normative accounting model

This section is the contract. Every task implements against it; the scenario
suite (Task 13) pins it with hand-computed numbers. It is also the source for
`docs/v1/vault-accounting.md`.

### Units, precision and rounding

- Paper USDC amounts, share balances, share prices and NAV are all
  `Numeric(38, 18)`, transported as plain decimal strings.
- All *derived state* (NAV components, display share price, PnL) quantizes with
  `money.q` (18 dp, ROUND_HALF_EVEN).
- All *conversions between USDC and shares* round **down** (`money.q_down`,
  18 dp, ROUND_DOWN) — always in the vault's favor, so rounding can only ever
  strand dust inside the vault, never create value an investor can extract:
  - shares minted on deposit: rounded down;
  - USDC paid on withdrawal: rounded down;
  - gross performance fee: rounded down;
  - developer share of the fee: rounded down; the protocol share is
    `gross − developer` **by subtraction, never independently rounded**, so
    `developer + protocol == gross` exactly, always.
- Basis-point parameters are integers, applied as `value * bps / 10000` via
  `money` helpers.

### Share mint/burn uses the exact proportional ratio, not the display price

The display share price is `q(nav / total_shares)` — a quantized *observation*.
Minting and burning use the unquantized ratio so repeated conversions cannot
compound display rounding:

```
first deposit (total_shares == 0):
    shares_minted = q_down(amount)                      # price is defined as 1.00
subsequent deposit:
    shares_minted = q_down(amount * total_shares / nav)
withdrawal:
    payout = q_down(shares_burned * nav / total_shares)
full withdrawal (shares_burned == total_shares):
    payout = q(nav)                                     # exact NAV, no dust left behind
```

### Share-price edge behavior (all explicit, all tested)

| State | Behavior |
|---|---|
| Empty vault (`total_shares == 0`) | `share_price = 1.00` regardless of residual dust NAV. First deposit re-initializes: high-water mark resets to `1.00`. |
| First deposit | Mints `amount` shares at `1.00`. |
| Full withdrawal (last investor) | Pays exact NAV, `total_shares → 0`, share price reports `1.00` again, account row keeps history. |
| Zero NAV with shares outstanding | `share_price = 0`. Deposits rejected (`VAULT_INSOLVENT`); withdrawals permitted and pay `0` (shares burn, explicit). |
| Negative NAV | Share price clamps to `0` for reporting; deposits rejected; a critical `ReconciliationAlert` is raised (`negative_equity`). |
| NAV unavailable (stale/missing mark) | Deposits **and** withdrawals rejected (`NAV_UNAVAILABLE`) — never priced against a zero or stale substitute. |

### The NAV formula (calculation version 1)

Phase 3 established: `vault.cash_balance = Σ completed deposits − Σ completed
withdrawals + settled realized PnL (fill PnL net of trading fees)`, and funding
accrues on `positions.funding_paid`/`realized_pnl` but **never** moves cash.
Therefore, per vault:

```
cash                     = vault.cash_balance
position_value           = Σ over OPEN positions of unrealized_pnl(position, fresh mark)
funding_net              = Σ over ALL positions of funding_paid          # signed
receivables              = max(funding_net, 0)
liabilities              = max(-funding_net, 0)
accrued_trading_fees     = 0        # trading fees settle into cash at fill time in V1;
                                    # recorded explicitly as 0, kept as a component
nav_pre_fee              = cash + position_value + receivables − liabilities − accrued_trading_fees

pre_fee_share_price      = q(nav_pre_fee / total_shares)      # 1.00 when total_shares == 0
accrued_performance_fees = q_down(max(0, pre_fee_share_price − high_water_mark)
                                  * total_shares * performance_fee_bps / 10000)

net_asset_value          = nav_pre_fee − accrued_performance_fees
share_price              = q(net_asset_value / total_shares)  # 1.00 when total_shares == 0
```

Deducting the *accrued* fee inside NAV is what makes deposits and withdrawals
between settlements fair: an investor entering above the high-water mark pays
the embedded accrual in the price they receive, and settlement itself (Task 8)
converts accrual → cash debit without moving the share price at all.

**Unavailable, never zero.** `position_value` requires a mark for every open
position no older than `settings.v1_nav_max_mark_age_seconds` (default `300`).
A stale or missing mark makes the whole calculation return an *unavailable*
result naming the offending markets; an unavailable NAV is recorded as a
snapshot with `status='unavailable'` and zeroed components **plus** the reason
in `reconciliation`, and every consumer (deposits, withdrawals, quotes,
settlement) must refuse rather than substitute.

**Snapshot triggers** (each writes one `NavSnapshot` with a `trigger` label):
`deposit`, `withdrawal`, `fill`, `position_close`, `funding`, `interval`,
`day_boundary`, `fee_settlement_before`, `fee_settlement_after`, `manual`.
`interval` and `day_boundary` snapshots carry a `period_key`
(`interval:<unix_bucket>` / `day:YYYY-MM-DD`) under a partial unique index so a
job running twice cannot double-write.

**Reconciliation metadata** (`reconciliation` JSON on every snapshot):
`{"open_positions": n, "marks": {market: price}, "max_mark_age_seconds": s,
"missing_markets": [...], "calculation_version": 1}`.

### The high-water-mark fee engine

The high-water mark is a **per-share price**, stored on `vaults.high_water_mark`
(exists since foundation, default `1.00`). Fees are computed per settlement
period, never per trade:

```
pre_fee_share_price = q(nav_pre_fee / total_shares)          # same value NAV uses
eligible_per_share  = max(0, pre_fee_share_price − high_water_mark)
eligible_profit     = q(eligible_per_share * total_shares)
gross_fee           = q_down(eligible_profit * performance_fee_bps / 10000)
developer_fee       = q_down(gross_fee * (10000 − protocol_fee_share_bps) / 10000)
protocol_fee        = gross_fee − developer_fee              # subtraction, exact
```

**Settlement** (only when `gross_fee > 0` and NAV is available), inside one
transaction with the vault row locked:

1. `NavSnapshot(trigger='fee_settlement_before')`.
2. Debit `vault.cash_balance` by `gross_fee`; append a `vault_transactions` row
   `transaction_type='performance_fee'`, `status='completed'` (system user =
   vault developer's user id, `idempotency_key = fee period key`).
3. Complete the `FeeAccrual` row: `status='settled'`, `settled_at`,
   `new_high_water_mark = post-settlement share price` (which equals the
   pre-settlement share price, because the accrual was already inside NAV).
4. Set `vault.high_water_mark = new_high_water_mark`.
5. `NavSnapshot(trigger='fee_settlement_after')`. The share price of the
   *after* snapshot must equal the *before* snapshot exactly — asserted in
   tests and by the invariant checker.

Developer and protocol earnings remain **simulated ledger records** on
`fee_accruals` (they are *not* credited to any paper USDC balance in V1 —
that is what "simulated developer performance fees" means; the earnings APIs
in Task 11 read these rows).

**Reversal** is a compensating pair, never an edit: a new `FeeAccrual` row with
negated amounts and `reversal_of_id` set, a compensating
`vault_transactions` row `transaction_type='performance_fee_reversal'`
crediting cash, and the vault's high-water mark restored to the reversed row's
`starting_high_water_mark`. Both rows stay in history forever.

**Fee-config integrity:** `performance_fee_bps` / `protocol_fee_share_bps`
edits are rejected while `vault.total_shares > 0` (`FEE_LOCKED`) — a developer
cannot change the fee retroactively for current investors. Config validation:
`0 ≤ performance_fee_bps ≤ settings.v1_max_performance_fee_bps` (default
`3000`), `0 ≤ protocol_fee_share_bps ≤ 10000`.

### Paper USDC balances

- `paper_balances`: one row per user, `balance ≥ 0` (CHECK), updated only
  inside a transaction that also appends a `paper_balance_entries` row —
  the ledger is authoritative, the row is the cached materialization.
- `paper_balance_entries` is append-only: `entry_type ∈ {initial_grant,
  admin_grant, deposit_debit, withdrawal_credit, adjustment}`, signed
  `amount`, `balance_after`, `reference_type`/`reference_id` (points at the
  `vault_transactions` row for deposit/withdrawal entries), unique
  `(user_id, entry_type, idempotency_key)` for idempotent mutation.
- Initial grant: on first authenticated read of `GET /v1/paper-balance` while
  `paper_deposits_enabled` is on, the user is granted
  `settings.v1_paper_initial_balance` (default `"10000"`) exactly once
  (idempotency key `"initial"`).
- Admin grants go through `POST /v1/admin/paper-grants` and write an
  `AuditEvent` (`action='paper_balance.grant'`).
- No endpoint accepts a client-supplied balance. Debits that would go negative
  raise `INSUFFICIENT_BALANCE`; the CHECK constraint is the last line.

### Error codes added in this phase

`NAV_UNAVAILABLE`, `INSUFFICIENT_BALANCE`, `INSUFFICIENT_SHARES`,
`CAPACITY_EXCEEDED`, `DEPOSITS_DISABLED`, `WITHDRAWALS_DISABLED`,
`VAULT_INSOLVENT`, `QUOTE_TOLERANCE_EXCEEDED`, `FEE_LOCKED`,
`ACCOUNTING_MISMATCH`.

### Return metrics (Task 9) — definitions

All price-based metrics read the `status='complete'` snapshot series only, and
return `null` (unavailable) when the window has no earlier snapshot — never a
fabricated 0.

- `24h/7d/30d return` = `price_now / price_at_or_before(cutoff) − 1`.
- `all_time return` = `price_now / first_complete_snapshot_price − 1`.
- `current drawdown` = `price_now / running_max(price) − 1` (≤ 0).
- `max drawdown` = min over the series of `price / running_max_so_far − 1`.
- `volatility` = stdev of UTC-daily close-to-close returns × `dsqrt(365)`
  (annualized), needs ≥ 2 daily returns.
- `best/worst day` = max/min UTC-daily return.
- `win rate` = closed positions with `realized_pnl > 0` ÷ closed positions.
- `profit factor` = Σ positive closed `realized_pnl` ÷ |Σ negative| (null if no losses).
- `average/peak leverage` = mean/max over snapshots of `gross_exposure / net_assets`
  (null when `net_assets ≤ 0` rows are excluded and none remain).
- `trade count` = filled orders; `vault age` = now − `vault.created_at`.

Deposits and withdrawals cannot distort any of these because the share price is
flow-invariant by construction (mint/burn at the exact ratio) — Scenario S9 in
Task 13 proves it: a deposit between two snapshots leaves every return metric
byte-identical.

---

## Tasks

### Task 1: Phase 4 schema — migration and models

**Files:**
- Create: `apps/api/alembic/versions/20260724_1200_phase4_vault_accounting.py`
- Modify: `apps/api/app/v1/models.py`
- Modify: `apps/api/app/v1/money.py` (add `q_down`)
- Modify: `apps/api/app/v1/errors.py` (add the ten Phase 4 codes)
- Modify: `apps/api/app/config.py`
- Test: `apps/api/app/tests/test_phase4_migration.py`, extend `apps/api/app/tests/test_phase3_money.py`

**Interfaces:**
- Consumes: existing `decimal_field`, `utcnow`, `SQLModel` patterns in `models.py`; Phase 3 migration `20260723_1200_phase3_execution.py` as the reversibility template.
- Produces: models `PaperBalance`, `PaperBalanceEntry`, `ReconciliationAlert`; new `NavSnapshot` columns `trigger: str`, `period_key: Optional[str]`, `status: str`, `calculation_version: int`, `receivables`, `liabilities`, `accrued_trading_fees`, `accrued_funding`, `accrued_performance_fees`, `gross_exposure` (all `Decimal`), `reconciliation: dict` (JSON); new `FeeAccrual` columns `period_key: str`, `total_shares: Decimal`, `new_high_water_mark: Optional[Decimal]`, `reversal_of_id: Optional[int]`, `settlement_transaction_id: Optional[int]`; `money.q_down(value) -> Decimal`; `ErrorCode.{NAV_UNAVAILABLE, INSUFFICIENT_BALANCE, INSUFFICIENT_SHARES, CAPACITY_EXCEEDED, DEPOSITS_DISABLED, WITHDRAWALS_DISABLED, VAULT_INSOLVENT, QUOTE_TOLERANCE_EXCEEDED, FEE_LOCKED, ACCOUNTING_MISMATCH}`; settings `v1_paper_initial_balance: str = "10000"`, `v1_nav_max_mark_age_seconds: int = 300`, `v1_nav_snapshot_interval_seconds: int = 3600`, `v1_deposit_quote_tolerance_bps: int = 50`, `v1_quote_ttl_seconds: int = 30`, `v1_fee_period_days: int = 30`, `v1_fee_settlement_enabled: bool = False`, `v1_max_performance_fee_bps: int = 3000`.

- [ ] **Step 1: Write failing model/primitive tests**

```python
# In test_phase3_money.py:
def test_q_down_truncates_toward_zero_at_18dp():
    from app.v1.money import q_down
    assert q_down(Decimal("0.3333333333333333339")) == Decimal("0.333333333333333333")
    assert format(q_down(Decimal("1")), "f") == "1.000000000000000000"

def test_q_down_rejects_floats():
    with pytest.raises(ValueError):
        q_down(0.1)
```

`test_phase4_migration.py` mirrors `test_phase3_migration.py`: upgrade → assert
new tables/columns/indexes exist (including the partial unique index
`uq_nav_snapshot_period` on `(vault_id, trigger, period_key) WHERE period_key IS NOT NULL`
and unique `uq_fee_accrual_period` on `(vault_id, period_key)`), downgrade →
assert clean removal, upgrade again.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest app/tests/test_phase4_migration.py -x -q` — FAIL (tables missing).

- [ ] **Step 3: Implement**

`money.q_down` is `q` with `rounding=ROUND_DOWN` (same float rejection, same
finite check, same working context). New models:

```python
class PaperBalance(SQLModel, table=True):
    __tablename__ = "paper_balances"
    __table_args__ = (
        Index("uq_paper_balance_user", "user_id", unique=True),
        CheckConstraint("balance >= 0", name="ck_paper_balance_nonnegative"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id")
    balance: Decimal = decimal_field("0")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PaperBalanceEntry(SQLModel, table=True):
    __tablename__ = "paper_balance_entries"
    __table_args__ = (
        Index("ix_paper_balance_entry_user_created", "user_id", "created_at"),
        Index("uq_paper_balance_entry_idempotency", "user_id", "entry_type", "idempotency_key", unique=True),
        CheckConstraint(
            "entry_type IN ('initial_grant','admin_grant','deposit_debit','withdrawal_credit','adjustment')",
            name="ck_paper_balance_entry_type",
        ),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    entry_type: str
    amount: Decimal = decimal_field("0")          # signed
    balance_after: Decimal = decimal_field("0")
    reference_type: str = ""
    reference_id: Optional[int] = None
    idempotency_key: str
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class ReconciliationAlert(SQLModel, table=True):
    __tablename__ = "reconciliation_alerts"
    __table_args__ = (Index("ix_reconciliation_alert_created", "created_at"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: Optional[int] = Field(default=None, foreign_key="vaults.id", index=True)
    check_name: str
    severity: str = "critical"
    message: str
    details: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: Optional[datetime] = None
```

`NavSnapshot` gains: `trigger: str = "manual"`, `period_key: Optional[str] = None`,
`status: str = "complete"` (+ CHECK `status IN ('complete','unavailable')`),
`calculation_version: int = 1`, the six new Decimal component columns, and
`reconciliation: dict` (JSON, named column). `FeeAccrual` gains the five
columns above plus a widened CHECK
`status IN ('pending','settled','cancelled','reversal')`. The migration is one
reversible script; use `op.batch_alter_table` for SQLite compatibility; partial
unique index via `postgresql_where=` and `sqlite_where=`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest app/tests/test_phase4_migration.py app/tests/test_phase3_money.py app/tests/test_phase3_migration.py app/tests/test_migration_doctor.py -q` — PASS.

- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add phase 4 vault accounting schema"
```

### Task 2: Pure share math (`shares.py`)

**Files:**
- Create: `apps/api/app/v1/vaults/__init__.py`, `apps/api/app/v1/vaults/shares.py`
- Create: `docs/v1/vault-accounting.md` (precision, rounding and share-math sections copied from the normative model in this plan)
- Test: `apps/api/app/tests/test_phase4_shares.py`

**Interfaces:**
- Consumes: `money.{q, q_down, mul, div, add, sub}`, `errors.{V1Error, ErrorCode}`.
- Produces (all pure functions over Decimals):
  - `share_price(nav: Decimal, total_shares: Decimal) -> Decimal` — `q(div(nav, total_shares))`; `Decimal("1")` when `total_shares == 0`; clamped to `0` when `nav < 0`.
  - `shares_for_deposit(amount: Decimal, nav: Decimal, total_shares: Decimal) -> Decimal` — first-deposit branch mints `q_down(amount)`; otherwise `q_down(amount * total_shares / nav)`; raises `V1Error(409, VAULT_INSOLVENT)` when `total_shares > 0 and nav <= 0`; raises `VALIDATION_ERROR` on `amount <= 0`.
  - `payout_for_shares(shares: Decimal, nav: Decimal, total_shares: Decimal) -> Decimal` — full-withdrawal branch (`shares == total_shares`) pays `max(q(nav), 0)`; otherwise `q_down(shares * nav / total_shares)` floored at 0; raises on `shares <= 0` or `shares > total_shares` (`INSUFFICIENT_SHARES`).

- [ ] **Step 1: Write failing tests**

```python
def test_first_deposit_mints_at_one():
    assert shares_for_deposit(D("1000"), D("0"), D("0")) == D("1000")

def test_deposit_at_higher_price():
    # NAV 1080 over 1000 shares → price 1.08; 540 deposit → exactly 500 shares
    assert shares_for_deposit(D("540"), D("1080"), D("1000")) == D("500")

def test_deposit_at_lower_price():
    # NAV 900 over 1000 shares → price 0.90; 450 deposit → exactly 500 shares
    assert shares_for_deposit(D("450"), D("900"), D("1000")) == D("500")

def test_mint_rounds_down_in_vaults_favor():
    # NAV 3 over 3 shares → deposit 1 mints 0.333… truncated at 18 dp
    assert shares_for_deposit(D("1"), D("3"), D("3")) == D("0.333333333333333333")

def test_full_withdrawal_pays_exact_nav():
    assert payout_for_shares(D("1000"), D("1080"), D("1000")) == D("1080")

def test_partial_withdrawal_rounds_down():
    # 1 share of NAV 1 over 3 shares → 0.333…3 truncated
    assert payout_for_shares(D("1"), D("1"), D("3")) == D("0.333333333333333333")

def test_zero_nav_blocks_deposit_but_allows_zero_payout():
    with pytest.raises(V1Error):
        shares_for_deposit(D("10"), D("0"), D("100"))
    assert payout_for_shares(D("40"), D("0"), D("100")) == D("0")

def test_share_price_edges():
    assert share_price(D("0.000000000000000001"), D("0")) == D("1")  # dust, empty vault
    assert share_price(D("-5"), D("100")) == D("0")                   # negative clamps
```

- [ ] **Step 2: Run to verify failure** — `python -m pytest app/tests/test_phase4_shares.py -q` — FAIL (module missing).
- [ ] **Step 3: Implement** exactly per the normative model, every step through `money` helpers.
- [ ] **Step 4: Run to verify pass** — same command, PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add pure vault share math with documented rounding"
```

### Task 3: Paper balance ledger + endpoints

**Files:**
- Create: `apps/api/app/v1/vaults/paper_balances.py`
- Modify: `apps/api/app/v1/routes.py` (`GET /v1/paper-balance`; `POST /v1/admin/paper-grants` on `admin_router`), `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase4_paper_balances.py`

**Interfaces:**
- Consumes: `services.get_or_create_user`, `_optional_principal`, `audit.record_audit_event`, `feature_flags.FeatureFlag.PAPER_DEPOSITS`, `idempotency.is_expected_unique_violation`.
- Produces:
  - `get_balance(session, user_id: int) -> PaperBalance` — row created lazily at 0, no grant.
  - `ensure_initial_grant(session, user_id: int) -> PaperBalance` — grants `settings.v1_paper_initial_balance` exactly once (entry idempotency key `"initial"`), only while `paper_deposits_enabled`; replay returns existing state.
  - `admin_grant(session, *, user_id: int, amount: Decimal, idempotency_key: str, note: str, actor: str) -> PaperBalanceEntry` — positive amounts only; writes an `AuditEvent` (`action="paper_balance.grant"`).
  - `debit(session, *, user_id, amount, entry_type, reference_type, reference_id, idempotency_key) -> PaperBalanceEntry` and `credit(...)` — run inside the caller's transaction; lock the `paper_balances` row `with_for_update()`; `amount` must be `> 0` (sign applied by the function); a debit that would go negative raises `V1Error(409, INSUFFICIENT_BALANCE)`; a duplicate `(user, entry_type, idempotency_key)` is detected and surfaced as `IDEMPOTENCY_REPLAY` carrying the original entry id.

- [ ] **Step 1: Write failing tests** — initial grant exactly once (two calls → one entry, balance `10000.000000000000000000`); grant suppressed while `paper_deposits_enabled` off; admin grant writes ledger + audit event and non-admin gets the admin_router's denial; debit below zero raises `INSUFFICIENT_BALANCE` and leaves no entry; duplicate debit key replays without a second debit; after any sequence, `paper_balances.balance == Σ paper_balance_entries.amount`.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** the service and both endpoints. `GET /v1/paper-balance` (auth required) calls `ensure_initial_grant` and returns `{balance, currency: "PAPER_USDC", initial_grant: bool}`.
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_paper_balances.py -q` and the full v1 suite unaffected.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add ledger-backed paper USDC balances"
```

### Task 4: NAV service (`nav.py`) + snapshot triggers

**Files:**
- Create: `apps/api/app/v1/vaults/nav.py`
- Modify: `apps/api/app/v1/execution/paper.py` (snapshot after fill settlement — `trigger='fill'`, or `'position_close'` when the delta closed), `apps/api/app/jobs/paper_engine.py` (snapshot per vault touched by `accrue_funding` — `trigger='funding'`; after job-settled limit fills — `trigger='fill'`), `apps/api/app/v1/owner_close.py` (`trigger='position_close'`)
- Test: `apps/api/app/tests/test_phase4_nav.py`

**Interfaces:**
- Consumes: `Vault`, `Position`, `NavSnapshot`, `money`, `shares.share_price`, `accounting.unrealized_pnl`, the market snapshot rows `update_mark_prices` maintains.
- Produces:

```python
@dataclass(frozen=True)
class NavResult:
    available: bool
    cash: Decimal
    position_value: Decimal
    receivables: Decimal
    liabilities: Decimal
    accrued_trading_fees: Decimal      # always 0 in calculation version 1
    accrued_funding: Decimal           # signed funding_net
    accrued_performance_fees: Decimal
    nav_pre_fee: Decimal
    net_asset_value: Decimal
    total_shares: Decimal
    share_price: Decimal
    gross_exposure: Decimal            # sum of |open position notional| at fresh marks
    missing_markets: tuple[str, ...]
    reconciliation: dict

def compute_nav(session, vault: Vault, *, now: datetime) -> NavResult: ...
def record_snapshot(session, vault: Vault, *, now: datetime, trigger: str,
                    period_key: str | None = None,
                    result: NavResult | None = None) -> NavSnapshot: ...
def require_available(result: NavResult) -> NavResult: ...   # raises V1Error(409, NAV_UNAVAILABLE)
```

`compute_nav` is THE calculation path — no other Phase 4 code computes NAV. It
loads open positions and their latest marks in bounded queries and applies the
normative formula at `calculation_version = 1`. An open position whose market
row is missing or older than `settings.v1_nav_max_mark_age_seconds` lands in
`missing_markets` and flips `available=False`; consumers call
`require_available` and refuse. `record_snapshot` writes the components, the
trigger, the reconciliation JSON, and refreshes the cached
`vault.net_asset_value / gross_asset_value / share_price` **only when
available**; a `period_key` unique collision returns the existing row
(job-ran-twice safety).

- [ ] **Step 1: Write failing tests** — hand-built vault: cash `1100`, one open long qty 10 entry 100 mark 102 (unrealized `+20`), `funding_paid = −3` on that position, fee `2000` bps, HWM `1.00`, shares `1000`:
  `nav_pre_fee = 1100 + 20 + 0 − 3 − 0 = 1117`, `pre_fee_price = 1.117`,
  `accrued fee = 0.117 × 1000 × 0.20 = 23.4`, `nav = 1093.6`, `price = 1.0936`.
  Stale-mark test: age the market row past 300s → `available is False`,
  `require_available` raises `NAV_UNAVAILABLE`, snapshot has
  `status='unavailable'` and `vault.share_price` unchanged. Duplicate
  `period_key` returns the first row and writes nothing. Each trigger site
  leaves exactly one snapshot with the right trigger label.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement**, then wire the three trigger sites.
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_nav.py app/tests/test_phase3_integration.py app/tests/test_phase3_jobs.py -q` — PASS (Phase 3 suites must not regress).
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add the single deterministic NAV path with snapshots"
```

### Task 5: Deposit quote + transactional deposit

**Files:**
- Create: `apps/api/app/v1/vaults/deposits.py`
- Modify: `apps/api/app/v1/investor_routes.py` (create the router in this task), `apps/api/app/v1/schemas.py`, `apps/api/app/main.py` (mount router)
- Test: `apps/api/app/tests/test_phase4_deposits.py`

**Interfaces:**
- Consumes: `paper_balances.debit`, `nav.{compute_nav, record_snapshot, require_available}`, `shares.shares_for_deposit`, `feature_flags`, `events`/`audit`, `VaultTransaction` idempotency unique index `uq_vault_transaction_idempotency`.
- Produces:
  - `quote_deposit(session, *, vault: Vault, user: User, amount: Decimal, now) -> DepositQuote` — validates everything, changes nothing.
  - `execute_deposit(session, *, vault_id: int, user: User, amount: Decimal, idempotency_key: str, quoted_share_price: Decimal | None, now) -> VaultTransaction`.
  - Endpoints: `POST /v1/vaults/{vault_id}/deposit/quote`, `POST /v1/vaults/{vault_id}/deposits` (both authenticated; deposits require `Idempotency-Key`).

**Validation order (both paths, exact codes):** authenticated (401) → vault
exists (404) → `paper_deposits_enabled` flag AND `vault.deposits_enabled`
(`DEPOSITS_DISABLED`) → vault `status == 'active'` and `mode == 'paper'`
(`DEPOSITS_DISABLED`) → agent published/eligible (existing deployment-active
check; `DEPOSITS_DISABLED`) → `amount > 0` (`VALIDATION_ERROR`) →
`amount >= vault.minimum_deposit` (`VALIDATION_ERROR`) → per-user max:
`account.total_deposited − account.total_withdrawn + amount ≤
vault.maximum_deposit_per_user` when the max is > 0 (`VALIDATION_ERROR`) →
NAV available (`NAV_UNAVAILABLE`) / solvent (`VAULT_INSOLVENT`) → capacity:
`nav.net_asset_value + amount ≤ vault.capacity` when capacity > 0
(`CAPACITY_EXCEEDED`) → paper balance sufficient (`INSUFFICIENT_BALANCE`).

**Quote response:** `{amount, share_price, estimated_shares,
performance_fee_bps, protocol_fee_share_bps, vault_mode, quote_expires_at:
now + v1_quote_ttl_seconds, risk_acknowledgement: RISK_ACK_TEXT}` where
`RISK_ACK_TEXT` is a module constant: `"Paper trading only. Simulated
balances have no monetary value. Agent performance is simulated and is not
investment advice."`

**Deposit transaction (single DB transaction):**
1. Resolve user; load claim on `vault_transactions` by
   `(vault_id, user_id, idempotency_key)` — an existing `completed` row replays
   (200 with the original body), a `pending/processing` row conflicts (409
   `IDEMPOTENCY_CONFLICT`).
2. Lock the `Vault` row `with_for_update()` (this serializes capacity), lock or
   create the `VaultAccount` row, lock the `PaperBalance` row.
3. `result = require_available(compute_nav(...))`; re-run the full validation
   list above against the locked state.
4. Quote tolerance: when `quoted_share_price` was supplied and
   `|result.share_price − quoted| / quoted > v1_deposit_quote_tolerance_bps/10000`,
   raise `V1Error(409, QUOTE_TOLERANCE_EXCEEDED, details={"current_share_price": …})`.
5. `minted = shares_for_deposit(amount, result.net_asset_value, result.total_shares)`.
6. Insert `VaultTransaction(transaction_type='deposit', status='processing', …)`
   and flush to get its id; on the unique-index race, classify with
   `is_expected_unique_violation` and replay/conflict as in step 1.
7. `paper_balances.debit(amount, entry_type='deposit_debit',
   reference_type='vault_transaction', reference_id=txn.id,
   idempotency_key=idempotency_key)` — exactly one debit per completed deposit.
8. `vault.cash_balance += amount`; `vault.total_shares += minted`;
   `account.share_balance += minted`; `account.total_deposited += amount`;
   update `account.average_entry_share_price` as the deposit-weighted average.
9. Complete the transaction row: `share_amount=minted`,
   `share_price=result.share_price`, `status='completed'`, `completed_at`.
10. `record_snapshot(trigger='deposit')`, `record_audit_event`, commit.

Two concurrent deposits cannot overshoot capacity because both must hold the
vault row lock through their capacity check and their `total_shares` write.

- [ ] **Step 1: Write failing tests** — quote math (1000 into empty vault → 1000 shares at 1.00; 540 into NAV 1080/1000 shares → 500 at 1.08); every rejection code in the validation list (one test each, driven through the HTTP endpoints); deposit debits paper balance exactly once and mints exactly the quoted shares; duplicate idempotency key → one transaction row, one debit entry, replay response; tolerance breach after moving the mark → `QUOTE_TOLERANCE_EXCEEDED`; a `deposit` snapshot exists after completion. Concurrency (capacity overshoot) is pinned in Task 13's release-gate scenario.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** service + router (`investor_routes.router`, prefix `/v1`, mounted in `main.py` after `v1_routes.router`).
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_deposits.py app/tests/test_openapi_contract.py -q`. **Every task that changes the API surface (5, 6, 7, 8, 10, 11, 12) regenerates `openapi/openapi.json` in the same commit** so the drift test stays green at every commit; Task 14 only records the final contract SHA.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add paper vault deposit quote and transactional deposit"
```

### Task 6: Withdrawal quote + transactional withdrawal

**Files:**
- Create: `apps/api/app/v1/vaults/withdrawals.py`
- Modify: `apps/api/app/v1/investor_routes.py`, `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase4_withdrawals.py`

**Interfaces:**
- Consumes: `paper_balances.credit`, `nav.*`, `shares.payout_for_shares`, same idempotency machinery as Task 5.
- Produces:
  - `quote_withdrawal(session, *, vault, user, shares_requested: Decimal | None, withdraw_all: bool, now) -> WithdrawalQuote`
  - `execute_withdrawal(session, *, vault_id, user, shares_requested, withdraw_all, idempotency_key, now) -> VaultTransaction`
  - Endpoints: `POST /v1/vaults/{vault_id}/withdrawal/quote`, `POST /v1/vaults/{vault_id}/withdrawals`.

Request accepts exactly one of `shares` (decimal string > 0) or
`withdraw_all: true` (422 otherwise). Validation: authenticated → vault exists
→ `paper_withdrawals_enabled` AND `vault.withdrawals_enabled`
(`WITHDRAWALS_DISABLED`) → account exists with `share_balance >= shares`
(`INSUFFICIENT_SHARES`) → NAV available (`NAV_UNAVAILABLE`; a zero/negative
NAV does **not** block — it pays 0 per the normative table). Quote returns
`{shares_to_burn, share_price, estimated_amount, fee: "0", available_liquidity:
q(vault.cash_balance), quote_expires_at}` — paper withdrawals settle
immediately from simulated cash; no instant-liquidity promise is encoded
anywhere that live mode could inherit (the field is named
`available_liquidity` and documented as paper-only in the schema docstring).

**Withdrawal transaction:** same locking order as deposit (vault → account →
paper balance; one fixed order everywhere so the two flows cannot deadlock).
`withdraw_all` resolves `shares = account.share_balance` under the lock.
`payout = payout_for_shares(shares, nav, total_shares)` — the full-withdrawal
branch applies when the account holds the entire supply. Burn:
`account.share_balance −= shares`, `vault.total_shares −= shares`,
`vault.cash_balance −= payout`, `account.total_withdrawn += payout`,
`paper_balances.credit(payout, entry_type='withdrawal_credit', …)` exactly
once, transaction row `transaction_type='withdraw'` completed,
`record_snapshot(trigger='withdrawal')`, audit event.

- [ ] **Step 1: Write failing tests** — partial withdrawal at a hand-computed price; full withdrawal empties the account, pays exact NAV and leaves `total_shares == 0` with the next `share_price` reporting `1.00`; `withdraw_all` + `shares` together → 422; over-balance → `INSUFFICIENT_SHARES`; duplicate key → one credit entry; zero-NAV vault burns shares for `0.000000000000000000`; withdrawal blocked when NAV unavailable; a `withdrawal` snapshot exists.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_withdrawals.py app/tests/test_phase4_deposits.py -q` — PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add paper vault withdrawal quote and transactional withdrawal"
```

### Task 7: Accounting invariants + critical alerts

**Files:**
- Create: `apps/api/app/v1/vaults/invariants.py`
- Modify: `apps/api/app/v1/routes.py` (admin `GET /v1/admin/accounting/invariants`), `apps/api/app/tests/conftest.py` (add `assert_vault_invariants` helper fixture)
- Test: `apps/api/app/tests/test_phase4_invariants.py`

**Interfaces:**
- Consumes: every Phase 4 table; `nav.compute_nav`; `events` for the alert `RuntimeEvent`.
- Produces:

```python
@dataclass(frozen=True)
class InvariantFinding:
    check: str
    vault_id: int | None
    message: str
    details: dict

def run_invariant_checks(session, *, vault_id: int | None = None,
                         now: datetime) -> list[InvariantFinding]: ...
def raise_alerts(session, findings: list[InvariantFinding]) -> list[ReconciliationAlert]: ...
```

Checks (each one named, each re-derived from the ledger, never from caches):
1. `share_supply` — Σ `vault_accounts.share_balance` == `vaults.total_shares`.
2. `share_nonnegative` — no `share_balance < 0`.
3. `paper_balance_nonnegative` and `paper_balance_ledger` — every
   `paper_balances.balance` == Σ its entries.
4. `deposit_debited_once` — every completed deposit transaction has exactly one
   `deposit_debit` entry referencing it, with equal amount.
5. `withdrawal_credited_once` — mirror of 4.
6. `investor_value` — for each account, `q_down(share_balance × share_price)`
   ≤ NAV share of the vault (value derivation consistent; exact equality on
   the sum: Σ investor values ≤ NAV, difference < 1 unit of dust per account).
7. `nav_components` — recompute NAV; when available, `cash + position_value +
   receivables − liabilities − accrued_trading_fees − accrued_performance_fees`
   == `net_asset_value` and the latest complete snapshot's components re-add to
   its stored `net_assets`.
8. `vault_cash_ledger` — `vault.cash_balance` == deposits − withdrawals −
   performance fees + fee reversals + settled realized PnL (extends the Phase 3
   `_check_vault_cash` derivation with the new transaction types).
9. `fee_split` — every `FeeAccrual`: `developer_fee + protocol_fee ==
   gross_performance_fee`.
10. `fee_settlement_price` — for every settled accrual, the `fee_settlement_before`
    and `fee_settlement_after` snapshots have identical `share_price`.

`raise_alerts` inserts one `ReconciliationAlert` per finding (severity
`critical`) and emits a `RuntimeEvent` (`event_type='accounting.alert'`) so the
existing SSE/alerting surface carries it. The admin endpoint runs the checks
read-only and returns findings without writing alerts unless `?raise=true`.
Launch smoke coverage: add an invariant sweep to
`postgres_release_gate.py` (all-vault `run_invariant_checks` must return zero
findings at the end of the gate run) — that is the "during launch smoke tests"
requirement.

- [ ] **Step 1: Write failing tests** — a clean vault yields zero findings; then corrupt each invariant one at a time in a fixture (e.g. bump `total_shares` by 1) and assert exactly the named finding appears, an alert row is written, and the runtime event is emitted.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement**, update `paper_engine._vault_baseline` to account for `performance_fee`/`performance_fee_reversal` transaction types (Phase 3's cash check must keep passing after Task 8 settles a fee).
- [ ] **Step 4: Run** — Phase 4 invariant tests + `test_phase3_jobs.py` — PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add ledger-derived accounting invariants with critical alerts"
```

### Task 8: High-water-mark fee engine

**Files:**
- Create: `apps/api/app/v1/vaults/fees.py`
- Modify: `apps/api/app/v1/routes.py` (admin `POST /v1/admin/vaults/{vault_id}/fees/settle`, admin `POST /v1/admin/fee-accruals/{accrual_id}/reverse`; reject fee-bps edits on the existing vault-config path while `total_shares > 0` with `FEE_LOCKED`), `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase4_fees.py`

**Interfaces:**
- Consumes: `nav.*`, `money`, `VaultTransaction`, `FeeAccrual`, `uq_fee_accrual_period`.
- Produces:
  - `compute_accrual(result: NavResult, vault: Vault) -> AccrualPreview` — pure: the formula block from the normative model, returning eligible profit, gross/developer/protocol fees.
  - `settle_fees(session, *, vault: Vault, period_start, period_end, period_key: str, now) -> FeeAccrual` — the 5-step settlement above; a `gross_fee == 0` period writes a `settled` accrual with zero amounts (auditable "nothing due"); double settlement is impossible: the `(vault_id, period_key)` unique index plus the vault row lock; replays return the existing accrual.
  - `reverse_settlement(session, *, accrual: FeeAccrual, reason: str, now) -> FeeAccrual` — compensating row (`status='reversal'`, negated amounts, `reversal_of_id`), compensating `performance_fee_reversal` transaction crediting cash, HWM restored to `accrual.starting_high_water_mark`; refuses to reverse twice.
  - `validate_fee_config(vault, *, performance_fee_bps, protocol_fee_share_bps) -> None` — range checks + `FEE_LOCKED` while shares are outstanding.

- [ ] **Step 1: Write failing tests** — hand-computed settlement: vault with shares `1000`, HWM `1.00`, cash `1100`, no positions, fee `2000` bps, protocol share `1000` bps → pre-fee price `1.10`, eligible profit `100`, gross `20`, developer `18`, protocol `2`; after settlement cash `1080`, accrued `0`, NAV `1080`, price `1.08` **unchanged from the pre-settlement (accrual-inclusive) price**, HWM `1.08`. Below-HWM period → zero accrual, HWM unchanged. Recovery-below vs recovery-above HWM. Settle twice with the same period key → one accrual. Reversal restores cash, HWM, and leaves both rows. Fee edit with investors → `FEE_LOCKED`; without investors → allowed. Per-trade fee absence: run three profitable fills through the Phase 3 path and assert `fee_accruals` stays empty until `settle_fees` runs.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_fees.py app/tests/test_phase4_invariants.py -q` — PASS (invariant checks 8–10 now exercise fee flows).
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add the high-water-mark performance fee engine"
```

### Task 9: Return and risk metrics (`returns.py`)

**Files:**
- Create: `apps/api/app/v1/vaults/returns.py`
- Test: `apps/api/app/tests/test_phase4_returns.py`

**Interfaces:**
- Consumes: `NavSnapshot` (complete rows only), `Position`, `Order`, `money.dsqrt`.
- Produces:

```python
@dataclass(frozen=True)
class VaultPerformance:
    return_24h: Decimal | None
    return_7d: Decimal | None
    return_30d: Decimal | None
    return_all_time: Decimal | None
    current_drawdown: Decimal | None
    max_drawdown: Decimal | None
    volatility: Decimal | None
    best_day: Decimal | None
    worst_day: Decimal | None
    win_rate: Decimal | None
    profit_factor: Decimal | None
    average_leverage: Decimal | None
    peak_leverage: Decimal | None
    trade_count: int
    vault_age_seconds: int
    calculation_version: int           # marks methodology; bumps are explicit

def compute_performance(session, vault: Vault, *, now: datetime) -> VaultPerformance: ...
def daily_series(session, vault_id: int, *, limit: int) -> list[tuple[date, Decimal]]: ...
```

Definitions are the normative list above. Only `status='complete'` snapshots
enter any series; `mode='paper'` vault history never mixes with shadow data
(shadow executions never wrote snapshots in Phase 3 — assert that in a test).
Missing history → `None` fields, serialized as `null`, never `0`.

- [ ] **Step 1: Write failing tests** — seed a snapshot series by hand
  (`1.00 → 1.10 → 0.99 → 1.155` on successive UTC days) and assert:
  all-time `+15.5%`, max drawdown `−10%` (0.99/1.10 − 1), current drawdown `0`
  (at the new high), best day `+16.6̅%` (1.155/0.99 − 1 quantized half-even),
  worst day `−10%`, volatility = `q(stdev([0.10, −0.1, 0.16̅…]) × dsqrt(365))`
  with the stdev hand-computed in the test; a vault with one snapshot returns
  all-`None` price metrics; a deposit inserted mid-series changes **nothing**
  (flow-invariance, Scenario S9's unit form).
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** with bounded queries (window cutoffs in SQL, not in Python over unlimited rows).
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add share-price-derived vault performance metrics"
```

### Task 10: Investor APIs

**Files:**
- Create: `apps/api/app/v1/vaults/portfolio.py`
- Modify: `apps/api/app/v1/investor_routes.py`, `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase4_investor_apis.py`

**Interfaces:**
- Consumes: `returns.compute_performance`, `nav`, `VaultAccount`, `VaultTransaction`, `PaperBalanceEntry`, the Phase 3 owner-reads cursor convention (id-descending, `cursor` = last seen id, `limit ≤ 100`).
- Produces endpoints (all investor-authenticated except the two public vault reads, which work with or without auth):

| Endpoint | Behavior |
|---|---|
| `GET /v1/portfolio` | Paper balance + one row per vault position: `{vault_id, vault_name, shares, share_price, value: q_down(shares × price), total_deposited, total_withdrawn, unrealized_return}`; vaults with unavailable NAV report `value: null, nav_status: "unavailable"`. Bounded: one query for accounts, one for vaults, one for latest snapshots. |
| `GET /v1/portfolio/activity` | Cursor-paginated merge of the caller's `vault_transactions` and non-deposit-linked `paper_balance_entries` (grants), newest first, `{cursor, items[], next_cursor}`. |
| `GET /v1/portfolio/vaults/{vault_id}` | The caller's account detail in one vault + that vault's public card. 404 when no account. |
| `GET /v1/vaults/{vault_id}` | Public vault card: name, mode (always visibly `paper`), status, share price, NAV, capacity, min/max deposit, fee bps, vault age, deposits/withdrawals enabled. **Never** any other investor's account data — response model has no such fields, pinned by test. |
| `GET /v1/vaults/{vault_id}/performance` | `VaultPerformance` serialized with `null` for unavailable metrics; response briefly cacheable (`Cache-Control: public, max-age=30`); authenticated balances are never cached (`Cache-Control: private, no-store` on portfolio endpoints). |
| `GET /v1/vaults/{vault_id}/nav` | Snapshot series, `interval ∈ {raw, hour, day}` (default `day`), `from`/`to` bounds, hard cap 500 points per response with downsampling by last-snapshot-per-bucket; ordered by the existing `ix_nav_vault_timestamp` index. Never the unlimited history. |

- [ ] **Step 1: Write failing tests** — portfolio math against a two-vault fixture; activity pagination walks with a stable cursor and no duplicates across pages; public vault card contains zero fields about accounts; another user's portfolio is invisible (401 without auth, own-data-only with); NAV series respects interval + cap (seed 600 snapshots, get ≤ 500); cache headers as specified.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS; also `python -m pytest app/tests -q -k "phase4"` green so far.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add investor portfolio and public vault APIs"
```

### Task 11: Developer earnings APIs

**Files:**
- Create: `apps/api/app/v1/vaults/earnings.py`
- Modify: `apps/api/app/v1/routes.py` (owner-scoped endpoints), `apps/api/app/v1/schemas.py`
- Test: `apps/api/app/tests/test_phase4_earnings.py`

**Interfaces:**
- Consumes: `FeeAccrual`, `fees.compute_accrual`, `nav.compute_nav`, `_owned_agent`/`_owned_vault` tenancy (404-not-403).
- Produces:
  - `GET /v1/agents/{agent_id}/earnings` — `{simulated: true, gross_vault_profit, high_water_mark, current_share_price, eligible_profit, pending_accrual: {gross, developer, protocol}, settled: {gross, developer, protocol}, currency: "PAPER_USDC"}`. `pending_accrual` is computed live from the current NAV; `settled` aggregates settled accruals net of reversals.
  - `GET /v1/agents/{agent_id}/earnings/periods` — cursor-paginated `FeeAccrual` history (settled, zero, and reversal rows all visible).
  - Every response carries `simulated: true` — public paper V1 pays nothing out.

- [ ] **Step 1: Write failing tests** — after the Task 8 settlement fixture: settled developer `18` / protocol `2`; after reversal both are `0` with the period list showing settlement + reversal rows; pending accrual matches `compute_accrual` against live NAV; a non-owner gets 404.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add simulated developer earnings APIs"
```

### Task 12: Background jobs (`vault_accounting.py`)

**Files:**
- Create: `apps/api/app/jobs/vault_accounting.py`
- Modify: `apps/api/app/v1/routes.py` (admin `POST /v1/admin/jobs/vault-accounting/run` trigger, mirroring how the paper-engine cycle is invoked — Phase 3 shipped `run_paper_engine_cycle` as a callable cycle function with no daemon scheduler; Phase 4 mirrors that exactly and does not invent one)
- Test: `apps/api/app/tests/test_phase4_jobs.py`

**Interfaces:**
- Consumes: `nav.record_snapshot`, `fees.settle_fees`, `invariants.{run_invariant_checks, raise_alerts}`, `returns.compute_performance`.
- Produces `run_vault_accounting_cycle(session, *, now: datetime) -> dict[str, int]` composed of independently idempotent steps, mirroring `run_paper_engine_cycle`'s report-only shape:
  1. `snapshot_interval` — for each active paper vault, `record_snapshot(trigger='interval', period_key=f"interval:{int(now.timestamp()) // v1_nav_snapshot_interval_seconds}")`.
  2. `snapshot_daily` — `trigger='day_boundary'`, `period_key=f"day:{now:%Y-%m-%d}"` (UTC).
  3. `performance_aggregation` — recompute `VaultPerformance` per vault and store it on the vault's cached metrics blob (or a small `vault_performance_cache` write-through keyed by vault, whichever the implementer finds already exists — if nothing exists, cache in-process per request is acceptable and this step becomes a no-op counter; do **not** add Redis authority for balances).
  4. `fee_estimation` — write nothing; count vaults whose live accrual > 0 (observability only).
  5. `fee_settlement` — only when `settings.v1_fee_settlement_enabled`; for each vault whose current period (aligned `v1_fee_period_days` buckets from vault creation) has ended, call `settle_fees` with `period_key=f"fee:{bucket_index}"`. The unique index + vault lock make two workers safe; the second worker's collision is swallowed as a replay and counted, not raised.
  6. `invariant_checks` — `raise_alerts(run_invariant_checks(...))`; alert count reported.
- Every step tolerates being run twice with the same `now` (unique keys), and crash-between-steps (each step is its own transaction scope, matching the Phase 3 job pattern).

- [ ] **Step 1: Write failing tests** — run the cycle twice at the same `now`: snapshot/accrual counts are `N` then `0`; day boundary writes one `day:` snapshot; fee settlement respects the flag, settles once across two sequential calls, and the double-run test drives two calls with a monkeypatched collision to prove the replay path; an induced share-supply corruption produces exactly one alert per cycle run (alerts are per-finding, deliberately repeated while unresolved — document this choice in the module docstring).
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement + wire scheduling next to the paper engine cycle.**
- [ ] **Step 4: Run** — `python -m pytest app/tests/test_phase4_jobs.py app/tests/test_phase3_jobs.py -q` — PASS.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat(v1): add idempotent vault accounting background jobs"
```

### Task 13: Deterministic scenario, concurrency and performance suites

**Files:**
- Test: `apps/api/app/tests/test_phase4_scenarios.py` (deterministic ledger scenarios), extend `apps/api/app/tests/postgres_release_gate.py` (true concurrency), `apps/api/app/tests/test_phase4_performance.py`

**Interfaces:** consumes everything; produces no new modules — this task is the
spec's 25-scenario acceptance net, every expectation hand-computed in comments.

The scenario file builds one shared fixture helper `vault_world()` (developer,
vault fee 2000 bps / protocol 1000 bps, two investors Alice and Bob with 10,000
paper USDC each, deposits+withdrawals enabled, one market with a controllable
mark). PnL is driven through the **real Phase 3 fill path** (market intents via
the runtime route helpers already used by `test_phase3_integration.py`), never
by poking `cash_balance` — with one exception: rounding scenarios may seed
exact NAV states directly and say so.

The 25 scenarios and their pinned expectations:

| # | Scenario | Pinned expectation (hand-computed) |
|---|---|---|
| S1 | Empty vault | price `1.00`, NAV `0`, performance all-null, quote for 0-amount rejected |
| S2 | First deposit 1000 | 1000 shares, NAV 1000, price `1.00`, paper balance 9000 |
| S3 | Deposit at higher price | after +100 realized (net of sim fees, exact value read from the S10 helper): Bob's 540 at price 1.08 → 500 shares |
| S4 | Deposit at lower price | after −100: price 0.90, Bob's 450 → 500 shares |
| S5 | Full withdrawal | last investor paid exact NAV, `total_shares == 0`, next price `1.00` |
| S6 | Partial withdrawal | 500 of Alice's 1000 shares at 1.08 → 540.000000000000000000 credited |
| S7 | Concurrent deposits near capacity | capacity 1500, two 800 deposits in parallel threads (postgres gate): exactly one completes, one `CAPACITY_EXCEEDED`, NAV ≤ 1500 |
| S8 | Duplicate deposit request | same idempotency key twice → one txn, one debit entry, identical response |
| S9 | Duplicate withdrawal request | mirror of S8 with one credit entry |
| S10 | Trading gain | fill sequence with hand-derived slippage/fee from the Phase 3 model constants; NAV/price asserted to 18 dp |
| S11 | Trading loss | mirror of S10 downward |
| S12 | Recovery below HWM | loss then partial recovery: accrued fee `0`, HWM unchanged |
| S13 | Recovery above HWM | fee only on `price − HWM`, not on the round trip |
| S14 | Deposit before fee settlement | depositor's entry price already embeds the accrual; settlement moves nothing for them |
| S15 | Deposit after fee settlement | enters at post-fee price; both depositors' values agree with hand math |
| S16 | Withdrawal before fee settlement | leaver pays their accrual share via the price; remaining investors unaffected by their exit |
| S17 | Withdrawal after fee settlement | payout at post-fee price equals S16's leaver payout (settlement timing is value-neutral) |
| S18 | Multiple investors at different prices | Alice@1.00, Bob@1.08, Carol@0.95: share sum == total, Σ values == NAV ± ≤2 dust units |
| S19 | Funding costs | funding accrual moves NAV via receivable/liability, not cash; components reconcile |
| S20 | Trading fees | fill fees reduce cash and NAV; `accrued_trading_fees` stays 0 (settled-at-fill documented) |
| S21 | Rounding edge cases | deposit 1 at price 3; withdraw it; dust stays in vault; invariants pass; investor never gains from rounding |
| S22 | Job running twice | Task 12's cycle twice → zero duplicate snapshots/accruals |
| S23 | Transaction rollback | monkeypatch the share-mint step to raise mid-deposit → balance undebited, no txn row, no shares, NAV unchanged |
| S24 | Compensating correction | fee reversal restores cash/HWM; both ledger rows immutable and visible |
| S25 | Invariant mismatch alert | corrupt `total_shares` → critical alert + runtime event |

After **every** scenario step, call the Task 7 `assert_vault_invariants`
fixture — the "after each transaction in tests" requirement.

`test_phase4_performance.py`: seed 10,000 snapshots + 500 transactions; assert
portfolio endpoint ≤ a fixed query count (use `count_queries` from conftest),
NAV series response ≤ 500 points and answers from the index (explain-plan
check on PostgreSQL gate only), performance endpoint p95 under 50 ms over 50
runs on the seeded data (generous, documented).

- [ ] **Step 1: Write the scenario suite (it is all test code; expectations first, in comments with the arithmetic shown).**
- [ ] **Step 2: Run** — `python -m pytest app/tests/test_phase4_scenarios.py -q`; fix any implementation defect it exposes (each fix gets its own minimal change; re-run Phase 4 + Phase 3 suites).
- [ ] **Step 3: Extend the postgres release gate with S7 and the deposit/withdrawal duplicate-under-concurrency probes (threaded, real row locks).**
- [ ] **Step 4: Run the full suite** — `python -m pytest app/tests -q` — everything green.
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "test(v1): add phase 4 deterministic accounting scenario suites"
```

### Task 14: Contract regeneration, verification evidence and completion report

**Files:**
- Regenerate: `openapi/openapi.json` (via the existing generation script the Phase 3 freeze used — see `test_openapi_contract.py` for the invocation)
- Modify: `docs/v1/vault-accounting.md` (final NAV/fee formulas, endpoint list, precision table — complete the document started in Task 2)
- Create: `docs/v1/phase4-verification.md`
- Test: full suite

**Steps:**
- [ ] **Step 1: Regenerate the committed OpenAPI contract**, record its SHA-256, confirm the drift test passes: `python -m pytest app/tests/test_openapi_contract.py -q`.
- [ ] **Step 2: Run the complete backend suite** — `python -m pytest app/tests -q` — record exact counts.
- [ ] **Step 3: Write `docs/v1/phase4-verification.md`** mapping each of the 15 acceptance criteria to the named test(s) that prove it, with the performance measurements from Task 13.
- [ ] **Step 4: Verify prohibitions** — grep-level assertion in the verification doc: no new `execution_mode` values, `restricted_live`/`public_live` flags untouched, no Redis balance writes (`grep -rn "redis" app/v1/vaults` is empty).
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "docs(v1): freeze the phase 4 contract and record verification evidence"
```

---

## Acceptance criteria → proof map (to be completed in Task 14)

| # | Criterion | Proving test |
|---|---|---|
| 1 | User receives paper USDC | `test_phase4_paper_balances` initial grant |
| 2 | Deposit debits it once | S8 + invariant check 4 |
| 3 | Shares minted correctly | S2–S4, `test_phase4_shares` |
| 4 | Vault trades change NAV | S10/S11 |
| 5 | Share price changes correctly | S10/S11 + `test_phase4_nav` |
| 6 | Portfolio value updates | `test_phase4_investor_apis` |
| 7 | Withdrawal burns shares | S5/S6 |
| 8 | Paper USDC credited once | S9 + invariant check 5 |
| 9 | Flows don't distort returns | S9-unit in `test_phase4_returns` + S14–S17 |
| 10 | Fees only above HWM | S12/S13 + `test_phase4_fees` |
| 11 | Developer/protocol splits reconcile | invariant check 9 + `test_phase4_earnings` |
| 12 | Invariant tests pass | Task 7 suite + per-scenario fixture |
| 13 | Concurrent transaction tests pass | S7 + postgres release gate |
| 14 | No real money enabled | Task 14 Step 4 + untouched Phase 3 gates |
| 15 | All tests pass | full-suite run recorded in verification doc |

## Execution notes for the controller

- One fresh implementer subagent per task; independent review gate per task
  (spec compliance + code quality, verified by execution); consolidated fix
  rounds; one commit per task — the Phase 3 process, unchanged.
- Task order is the dependency order; Tasks 5 and 6 may not be parallelized
  with each other (shared router/schemas); Tasks 9/10/11 may run after 8.
- The SQLite suite is the default loop; the PostgreSQL release gate covers
  true concurrency (S7) exactly as Phase 3's gates do.
- Phase 3 suites are regression gates for every task: `test_phase3_*` must
  stay green after every commit, especially after the Task 4 snapshot hooks
  and the Task 7 `_vault_baseline` change.
