# Purp V1 Paper Execution Model

The normative description of how Purp simulates a fill. Implemented in
`apps/api/app/v1/execution/model.py`; every claim below is covered by a test in
`apps/api/app/tests/test_phase3_execution_model.py`.

## Design intent

A paper track record exists so a developer can decide whether to risk real
capital. A simulator that flatters the agent is therefore worse than no
simulator at all. This model is deliberately pessimistic: it **always** charges
a spread, **always** charges price impact, and **always** charges a fee. It
never fills a limit order simply because the order was placed.

The model is **deterministic**. It contains no randomness and reads no clock,
so any historical fill can be reproduced exactly from the market snapshot row
that produced it. Reproducibility is what makes the record auditable.

## Inputs

Per market, from Purp's existing normalized snapshot cache — never from a live
provider call at execution time:

| Field | Use |
|---|---|
| `mark_price` | Reference when top-of-book is unavailable; mark-to-market |
| `best_bid` / `best_ask` | Reference for sells / buys |
| `recent_volume` | Rolling 24-hour volume, the liquidity basis |
| `funding_rate` | Perpetual funding accrual |

## 1. Reference price

A buy references the **ask**; a sell references the **bid**.

When top-of-book is unavailable — or is one-sided, which is treated as
unavailable — a book is synthesized around a fresh mark:

```
half_spread = mark_price * SYNTHETIC_SPREAD_BPS / 20000
ask         = mark_price + half_spread
bid         = mark_price - half_spread
```

A one-sided book is treated as absent deliberately: pricing sells from a real
bid while pricing buys from a synthetic ask would make the two directions
inconsistent with each other.

## 2. Participation

Depth available in a single fill window is a fixed fraction of rolling volume:

```
window_liquidity   = recent_volume * PARTICIPATION_RATE
requested_notional = reference_price * requested_quantity
fillable_notional  = reference_price * min(requested_quantity,
                                           window_liquidity / reference_price)
participation      = fillable_notional / window_liquidity
```

Impact is charged on the size that **actually fills**, not on the size that was
requested. This matters: charging impact on the requested size would make a
limit order that fills partially cheaper than the market order that fills the
same amount, and an agent would learn to attach a non-binding limit to every
order. Because the fillable notional is clamped to the window, `participation`
is therefore always in `[0, 1]`.

`requested_notional` is not used for pricing. It is used only to decide
*whether* the order fills partially — see §6.

A market reporting **zero volume is fully illiquid**, not free to trade. It
receives the maximum slippage, never zero, and fills nothing.

## 3. Slippage

Linear-plus-square-root impact, in basis points, capped:

```
slippage_bps = BASE_IMPACT_BPS
             + LINEAR_IMPACT_BPS * participation
             + SQRT_IMPACT_BPS   * sqrt(participation)
slippage_bps = min(slippage_bps, MAX_MODEL_SLIPPAGE_BPS)
```

Because `participation` is clamped to `[0, 1]` (§2), impact from a filling
order saturates at `BASE + LINEAR + SQRT` = **66 bps**. The
`MAX_MODEL_SLIPPAGE_BPS` cap of 500 therefore binds only the zero-liquidity
case, where nothing fills anyway; it is a floor against a divide-by-zero
reading as free execution, not a cap reachable by trading size.

`sqrt` uses `Decimal.sqrt()` under a pinned 28-digit context, then quantizes to
18 dp — never `math.sqrt`, which would reintroduce a float and make results
platform-dependent.

## 4. Execution price

```
buy  fill_price = reference * (1 + slippage_bps / 10000)
sell fill_price = reference * (1 - slippage_bps / 10000)
```

## 5. Fees

Fees are **additive to cost, never netted into the price**, so the fill price
stays comparable to the market price a developer can independently verify.

```
taker (market, and any crossing order):  fee = |fill_notional| * TAKER_FEE_BPS / 10000
maker (resting limit that later fills):  fee = |fill_notional| * MAKER_FEE_BPS / 10000
```

A limit order that crosses the book at submission is marketable and therefore
takes liquidity: it pays the **taker** fee. `is_maker` is reserved for the
resting-limit path.

More strongly, a limit whose price constrains nothing costs **exactly** the
same as the equivalent market order — same fill price, same slippage, same
fillable quantity, same fee — because both paths charge impact on the size
that actually fills, never on the size that was requested. This is the
invariant a property test pins field for field
(`test_a_non_binding_limit_is_priced_exactly_like_a_market_order`). Were it
otherwise, attaching a nonsense limit would be a strictly dominant order type
and every fill in the track record would be flattered by it.

`realized_pnl` is already net of fees and funding. `fees_paid` and
`funding_paid` are informational components of that number, not additional
deductions — a NAV formula writing `realized_pnl - fees_paid` double-counts.

## 6. Partial fills

When `requested_notional > window_liquidity`, only `window_liquidity` worth
fills in this window. (This is the one place the *requested* size is used;
pricing uses the fillable size — see §2.) The remainder is handled by time in
force:

| TIF | Behavior on an unfilled remainder |
|---|---|
| `gtc` | Rests; re-evaluated by the limit-order job until `expires_at` |
| `ioc` | Remainder cancelled immediately |
| `fok` | Whole order rejected unless it fills in one window |

## 7. Limit orders

A limit order fills **only when the market crosses it**:

```
buy  fills when best_ask <= limit_price
sell fills when best_bid >= limit_price
```

The fill price is the **better of the limit and the impacted book price** — a
limit is a bound the fill may not breach, not the price every order receives.

If modeled impact would push the price through the limit, the **size** is
reduced, not the price: the model fills the largest quantized quantity whose
own impact keeps the price at or inside the limit, found by deterministic
bisection over whole quanta. Filling the full size at a price clamped back to
the limit would hand the agent the modeled impact for free.

Slippage is charged on that reduced size, so the quoted `slippage_bps` always
matches the `fillable_quantity` actually returned. Because base impact is
charged on any fill, a limit set exactly at the reference price cannot fill at
all and the function returns `None`.

## 8. Funding

Perpetual funding accrues per open position on the funding job:

```
amount = funding_rate * position_notional * elapsed_hours / 8
```

signed against the position side, written as a `PositionFundingAccrual` row
keyed `"<market>:<iso-hour>"`. That key carries a unique index, which is what
makes the funding job safe to run twice, on two workers, or after a crash
mid-cycle.

## Constants

| Constant | Value |
|---|---|
| `SYNTHETIC_SPREAD_BPS` | 8 |
| `PARTICIPATION_RATE` | 0.0005 |
| `BASE_IMPACT_BPS` | 1 |
| `LINEAR_IMPACT_BPS` | 40 |
| `SQRT_IMPACT_BPS` | 25 |
| `MAX_MODEL_SLIPPAGE_BPS` | 500 — reachable only on a zero-liquidity market, where nothing fills (see §3) |
| `TAKER_FEE_BPS` | 5 |
| `MAKER_FEE_BPS` | 2 |

These are module-level and explicit rather than configuration rows, so a
recorded paper track record cannot be quietly improved by editing settings.

## Worked example

Market buy, 1 unit, `bid = 99`, `ask = 101`, `recent_volume = 10,000,000`.

```
window_liquidity = 10,000,000 * 0.0005          = 5,000
order_notional   = 101 * 1                       = 101
participation    = 101 / 5,000                   = 0.0202
slippage_bps     = 1 + 40*0.0202 + 25*sqrt(0.0202)
                 = 1 + 0.808 + 3.5533            = 5.3612
fill_price       = 101 * (1 + 5.3612/10000)      = 101.0541...
fee              = 101.0541 * 1 * 5 / 10000      = 0.0505...
```

(The exact value the code computes is `5.361167600887973875`.)

The agent asked to buy at 100 (mark) and paid 101.054 plus 0.051 in fees — a
cost of roughly **110 bps against mark one way**, so roughly **220 bps round
trip**, before any price movement. That gap is the number the model exists to
make visible.

## Boundaries

- No real venue is contacted, at any point, by any code path in this package.
- `Order.execution_mode` is constrained at the database level to `paper` or
  `shadow` (`ck_order_execution_mode_simulated`). That constraint is the sole
  database-level "no real order" guarantee, and widening it *is* deleting the
  gate.
- `Order.venue` records which book priced the order and is deliberately
  unconstrained, so adding a market never touches the safety constraint. A
  shadow order must name it (`ck_order_shadow_names_its_venue`); a paper order
  priced from Purp's normalized cache leaves it `''`.
- Shadow orders are priced identically but never touch vault cash, positions,
  or public performance.
