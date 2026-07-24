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

## NAV formula *(completed with Task 4)*

## High-water-mark performance fee *(completed with Task 8)*

## Endpoints *(completed with Task 14)*
