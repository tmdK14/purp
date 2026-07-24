# V1 Vault Accounting (Phase 4)

Normative reference for paper-investor accounting: precision, rounding,
share math, NAV, and the high-water-mark performance fee. The implementation
lives in `apps/api/app/v1/vaults/`; every rule here is pinned by a test.

Sections marked *(added in later Phase 4 tasks)* are completed as those
tasks land; nothing in this document is aspirational once Phase 4 closes.

## Units and precision

- Paper USDC amounts, share balances, share prices and NAV are all stored as
  `Numeric(38, 18)` and transported as plain decimal strings.
- All arithmetic goes through `app/v1/money.py` helpers at a pinned 60-digit
  working precision. Floats are rejected by type, everywhere, including
  intermediates.
- Basis-point parameters are integers, applied as `value * bps / 10000`.

## Rounding rules

Two quantizers exist, and which one applies is a semantic decision:

| Quantizer | Rounding | Used for |
|---|---|---|
| `q` | 18 dp, ROUND_HALF_EVEN | Derived *state*: NAV components, display share price, PnL |
| `q_down` | 18 dp, ROUND_DOWN | *Conversions* between USDC and shares: mint, burn, fee amounts |

Conversions round **down — in the vault's favor** — so rounding can only
strand dust inside the vault, never create value an investor can extract by
cycling deposits and withdrawals:

- shares minted on deposit: rounded down;
- USDC paid on withdrawal: rounded down;
- gross performance fee: rounded down;
- developer share of the fee: rounded down; the protocol share is
  `gross − developer` **by subtraction, never independently rounded**, so
  `developer + protocol == gross` exactly, always.

## Share math (`vaults/shares.py`)

The display share price is `q(nav / total_shares)` — a quantized
*observation*. Minting and burning use the unquantized exact ratio so
repeated conversions cannot compound display rounding:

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

### Edge behavior

| State | Behavior |
|---|---|
| Empty vault (`total_shares == 0`) | `share_price = 1.00` regardless of residual dust NAV. First deposit re-initializes; residual dust accrues to the new depositor (bounded by prior truncation, ≤ a few 10⁻¹⁸ units). |
| First deposit | Mints `amount` shares at `1.00`. |
| Full withdrawal (last investor) | Pays exact quantized NAV, `total_shares → 0`, price reports `1.00` again. |
| Zero NAV with shares outstanding | `share_price = 0`. Deposits rejected (`VAULT_INSOLVENT`); withdrawals permitted and pay `0` (the burn is explicit). |
| Negative NAV | Price clamps to `0` for reporting; deposits rejected; a critical reconciliation alert is raised. |
| NAV unavailable (stale/missing mark) | Deposits **and** withdrawals rejected (`NAV_UNAVAILABLE`) — nothing is ever priced against a zero or stale substitute. |

## NAV formula (calculation version 1, `vaults/nav.py`)

Phase 3 established: `vault.cash_balance = Σ completed deposits − Σ completed
withdrawals − Σ performance fees + Σ fee reversals + settled realized PnL
(fill PnL net of trading fees)`, and funding accrues on positions but never
moves cash. Per vault:

```
cash                     = vault.cash_balance
position_value           = Σ over OPEN positions of unrealized PnL at fresh marks
funding_net              = Σ over ALL positions of funding_paid          # signed
receivables              = max(funding_net, 0)
liabilities              = max(-funding_net, 0)
accrued_trading_fees     = 0    # trading fees settle into cash at fill time in V1
nav_pre_fee              = cash + position_value + receivables − liabilities
                           − accrued_trading_fees

pre_fee_share_price      = q(nav_pre_fee / total_shares)      # 1.00 when shares == 0
accrued_performance_fees = q_down(max(0, pre_fee_share_price − high_water_mark)
                                  × total_shares × performance_fee_bps / 10000)

net_asset_value          = nav_pre_fee − accrued_performance_fees
share_price              = q(net_asset_value / total_shares)  # 1.00 when shares == 0
```

**Unavailable, never zero.** Every open position needs a mark from the shared
normalized market cache that is fresh by the cache's own classification and no
older than `v1_nav_max_mark_age_seconds` (default 300). A stale or missing
mark makes the whole calculation *unavailable*, naming the offending markets;
deposits, withdrawals, quotes and settlement all refuse rather than price
against a substitute. An unavailable snapshot is recorded with
`status='unavailable'` and the reason in its `reconciliation` JSON, and never
refreshes the vault's cached price.

**Snapshot triggers:** `deposit`, `withdrawal`, `fill`, `position_close`,
`funding`, `interval`, `day_boundary`, `fee_settlement_before`,
`fee_settlement_after`, `manual`. Periodic triggers carry a `period_key`
under a partial unique index, so a job running twice cannot double-write.

## High-water-mark performance fee (`vaults/fees.py`)

The high-water mark is a per-share price on the vault row. Fees are computed
per settlement period, never per trade:

```
eligible_per_share = max(0, pre_fee_share_price − high_water_mark)
eligible_profit    = q(eligible_per_share × total_shares)
gross_fee          = q_down(eligible_profit × performance_fee_bps / 10000)
developer_fee      = q_down(gross_fee × (10000 − protocol_fee_share_bps) / 10000)
protocol_fee       = gross_fee − developer_fee        # subtraction, exact
```

Because the *accrued* fee is already deducted inside NAV, settlement converts
accrual into a cash debit plus earnings records **without moving the share
price** — the `fee_settlement_before`/`fee_settlement_after` snapshots carry
identical prices (engine tripwire + invariant check). The new high-water mark
is the (unchanged) post-fee share price.

**Crystallization at flows.** Before any mint or burn, a due accrual is
settled first (`period_key = flow:<user>:<idempotency key>`). Without this, a
deposit above the mark would grow the accrued fee against the depositor's own
principal and move the share price at deposit time — the classic global-HWM
defect. Crystallizing first is price-neutral, auditable, and makes settlement
timing value-neutral for every investor (scenarios S14–S17 pin this).

**Reversal** is a compensating pair: a `status='reversal'` accrual with
negated amounts pointing at the settled original, a
`performance_fee_reversal` transaction crediting cash back, and the mark
restored. Nothing is ever edited.

**Generation reset.** A fully emptied vault (`total_shares == 0`) begins a
new economic generation on its next first mint: the share series re-prices at
1.00 and the high-water mark resets to 1.00 with it. The old generation's due
fee was crystallized before its final burn, so nothing is forgiven — but the
old mark never exempts the new generation's first band of profit.

**Reserved key namespace.** Every system-generated
`vault_transactions.idempotency_key` (settlement, flow crystallization,
reversal) is built by `vaults/system_keys.py` under the reserved `sys:`
prefix; client `Idempotency-Key` headers claiming that prefix are rejected
422 before any mutation, and system inserts are savepoint-guarded into typed
409 conflicts. Client deposit/withdrawal retries carrying the same key with a
different payload are `IDEMPOTENCY_CONFLICT` (canonical request hash), and
paper-ledger entry keys are vault-scoped.

**Config integrity:** `performance_fee_bps ≤ v1_max_performance_fee_bps`
(default 3000); terms are locked (`FEE_LOCKED`) while `total_shares > 0` — a
developer can never change the fee retroactively for current investors.
Earnings stay simulated ledger records; nothing is paid out in paper V1.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/paper-balance` | Caller's paper USDC (applies the one-time initial grant) |
| POST | `/v1/admin/paper-grants` | Admin grant, audited, idempotent |
| POST | `/v1/vaults/{id}/deposit/quote` | Deposit quote (changes nothing) |
| POST | `/v1/vaults/{id}/deposits` | Transactional deposit |
| POST | `/v1/vaults/{id}/withdrawal/quote` | Withdrawal quote (changes nothing) |
| POST | `/v1/vaults/{id}/withdrawals` | Transactional withdrawal |
| GET | `/v1/portfolio` | Balance + per-vault positions (private, no-store) |
| GET | `/v1/portfolio/activity` | Cursor-paginated ledger activity |
| GET | `/v1/portfolio/vaults/{id}` | Caller's position in one vault |
| GET | `/v1/vaults/{id}` | Owner: full record; public: card without account data |
| GET | `/v1/vaults/{id}/performance` | Metrics, `null` when unavailable, 30s public cache |
| GET | `/v1/vaults/{id}/nav` | Downsampled series, ≤500 points, `raw/hour/day` |
| PATCH | `/v1/vaults/{id}/fees` | Owner fee config; `FEE_LOCKED` with investors |
| GET | `/v1/agents/{id}/earnings` | Simulated developer earnings summary |
| GET | `/v1/agents/{id}/earnings/periods` | Accrual history incl. reversals |
| POST | `/v1/admin/vaults/{id}/fees/settle` | Settle a period (idempotent by period key) |
| POST | `/v1/admin/fee-accruals/{id}/reverse` | Compensating reversal |
| GET | `/v1/admin/accounting/invariants` | Ledger-derived invariant diagnostics |
| POST | `/v1/admin/jobs/vault-accounting/run` | One idempotent job cycle |
