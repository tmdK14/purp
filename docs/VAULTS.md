# Agent Vaults — how they work

A vault is a **copy‑trading strategy that mirrors the consensus positioning of a
curated cohort of skilled Hyperliquid and Lighter traders**, sized and bounded by Purp. This
document is the end‑to‑end reference: how a wallet becomes a vote, how votes
become a position, how that position is marked, and how a real order would be
placed once execution is wired to the signal.

> **Status today: paper only.** Every shipped vault has `status = "paper"`. It
> forward‑records a simulated NAV against a buy‑and‑hold baseline and **accepts
> no deposits and places no real orders**. The execution engine described in
> [§8](#8-execution--how-a-real-trade-would-be-placed) exists and is tested, but
> nothing currently turns a vault's target allocation into an order. That bridge
> is the one remaining gap.

---

## 1. The one‑paragraph version

Every six hours Purp rebuilds a 76-account candidate roster (60 Hyperliquid and
16 Lighter by default). Every ~30 minutes it reads public positions, fills,
visible spot balances, cash flows, and equity. Source fills are reconstructed
into independent open-to-close/reversal episodes; only forward episodes whose
delayed paper copies have a positive lower confidence bound can qualify. For each
coin the eligible wallets cast a **direction vote** (long or short) weighted by
coin copyability, evidence confidence, portfolio budget, behavioral independence,
exposure visibility, freshness, and leverage safety. Correlated wallets collapse
into one strategy cluster. If enough independent clusters agree and the signal's
confidence interval clears zero and modeled cost, the vault acts; otherwise it
sits in cash. The
vault is then **marked to market** on the venue with the cheapest modeled
execution, net of funding and trading costs, and the result is appended to the
vault's forward record. Which coins get a vault is chosen automatically from
cohort coverage, up to a slot cap.

Nothing about direction is hand‑set. The cohort decides long or short in real
time — the vault is agentic by design.

---

## 2. Data model

| Table | Role |
|---|---|
| `tracked_wallets` | The curated addresses being observed. |
| `wallet_snapshots` | Point‑in‑time account equity per wallet (deposit‑adjusted). |
| `wallet_position_snapshots` | Per‑coin signed size and notional at each observation. |
| `wallet_fill_events` | Immutable source fills with source and Purp-ingestion timestamps. |
| `wallet_trade_episodes` | Independent forward open-to-close/reversal decisions and delayed-copy outcomes. |
| `wallet_cashflows` | Deposits/withdrawals, so equity growth is separated from PnL. |
| `wallet_scores` | Separate trader-quality and global copyability scores. |
| `wallet_coin_scores` | Coin-specialist copyability, confidence, and eligibility. |
| `wallet_cohorts` / `wallet_cohort_members` | The qualified set a vault draws from. |
| `paper_vaults` | One per coin: cohort link + signal thresholds. |
| `paper_vault_snapshots` | The forward record: allocation, NAV, hold NAV, costs, per tick. |
| `strategy_listings` | The public marketplace card (name, fees, status). |

Execution (real orders) uses a separate control plane — `agent_trading_accounts`,
`execution_intents`, `execution_fills`, `position_reconciliations` — covered in
[§8](#8-execution--how-a-real-trade-would-be-placed).

---

## 3. The collection loop

`collect_wallet_intelligence_once()` runs on startup and then every
`PURP_WALLET_COLLECT_INTERVAL_SECONDS` (default **1800s**). One pass:

1. **Discover.** Every six hours, refresh Hyperliquid candidates from its public
   performance leaderboard and Lighter candidates from recent public perp trades,
   then screen Lighter accounts for material equity and positions. Each venue is
   committed independently, so one bad feed preserves only that venue's prior roster.
   Static Hyperliquid seeds are used only when discovery is explicitly disabled.
2. **Observe.** For each active account, fetch public perp and visible spot state,
   forward fills, and recent cashflows from Hyperliquid or Lighter. Deposits and
   withdrawals are subtracted to get **adjusted equity**, so wiring in capital
   never reads as a return. Cashflow accounting starts at first sighting —
   history before we watched it is starting equity, not performance.
3. **Reconstruct episodes.** Persist unseen fills idempotently and rebuild
   open-to-close/reversal episodes. A delayed REST fill is paper-filled at the
   market Purp actually observed, not at the source trader's earlier price.
4. **Score.** Recompute trader quality separately from global and coin-specific
   copyability ([§4](#4-wallet-scoring)).
5. **Maintain the cohort.** Add/enable wallets that qualify, disable those that
   no longer do ([§5](#5-the-cohort)).
6. **Pick the universe.** Rank covered coins and fill open vault slots
   ([§6](#6-vault-universe-selection)).
7. **Tick every vault.** Recompute consensus, route to a venue, mark NAV
   ([§7](#7-the-consensus-signal) and [§7.4](#74-marking-to-market)).

Alongside polling, `wallet_event_stream_loop()` rotates batches of ten Hyperliquid
user-fill subscriptions (its documented per-IP user limit), immediately refreshes
the changed wallet state, recomputes signals, and ticks affected paper state. The
REST pass remains authoritative reconciliation after disconnects. Both paths write
the same idempotent event contract. Fill rows preserve source, ingestion, decision,
and simulated-fill time boundaries.

---

## 4. Wallet scoring

Purp maintains two deliberately different scores:

- **Trader quality** summarizes the wallet's own deposit-adjusted equity path.
- **Copyability** measures what Purp could earn after it observed the source
  decisions and paid a conservative round-trip execution cost.

Trader quality retains the original risk, drawdown, consistency, return, and
longevity components for diagnostics. It cannot qualify a vote by itself.

From the equity series it derives period returns, then five components (each
0–100):

| Component | Definition | Weight |
|---|---|---:|
| Risk‑adjusted | `clamp(50 + (mean/σ of returns)·20, 0, 100)` | **30%** |
| Drawdown | `max(0, 100 − maxDrawdown·250)` | **25%** |
| Consistency | share of positive‑return periods × 100 | **20%** |
| Return | `clamp(50 + totalReturn·200, 0, 100)` | **15%** |
| Longevity | `min(100, observedDays / 90 · 100)` | **10%** |

```
skill = 0.30·risk + 0.25·drawdown + 0.20·consistency + 0.15·return + 0.10·longevity
```

Copyability uses completed forward episodes only. Its 0–100 score combines
copyable risk-adjusted alpha (35%), directional accuracy (20%), drawdown control
(15%), detection timeliness (10%), consistency (10%), and sample confidence
(10%). Bayesian shrinkage pulls small samples toward 50.

A globally qualified wallet needs at least 20 completed episodes, 14 active days,
three assets, and a positive one-sided 95% lower confidence bound on copy alpha.
A specialist can qualify for one coin after meeting the same episode/day/LCB gates
in that coin; it does not gain voting rights elsewhere. The 24 equity observations
remain a forward-observation-period guard, not a stand-in for 24 trades.

---

## 5. The cohort

A vault draws its votes from a **cohort** — the default is `hl-top-balanced`,
requiring `min_skill_score = 50`, `min_trade_episodes = 20`,
`min_active_days = 14`, and `min_observations = 24`. Each pass,
`maintain_default_cohort` adds newly qualified wallets and disables ones that
slip below the bar (they rejoin automatically if they recover). A vault always
reads the *current* enabled membership, so a wallet that stops qualifying simply
stops voting.

---

## 6. Vault universe selection

Vault coins are **chosen, not hardcoded**. `rank_candidate_coins` +
`sync_vault_universe` fill up to `PURP_VAULT_MAX_COUNT` (**10**) slots:

- **Coverage‑gated.** A coin is only a candidate if the cohort actually holds it
  with enough independent voices to clear the effective‑voices floor. A hot coin
  no tracked wallet trades is never listed, because it would forward‑record a
  permanently flat NAV.
- **Ranked by potential.** Among covered coins:
  ```
  potential = 0.35·breadth + 0.30·conviction + 0.20·feedInterest + 0.15·costDrag
  ```
  where `breadth = min(1, effectiveVoices/8)`, `conviction = min(1, |rawVerdict|)`,
  `feedInterest = interestScore/100` (the coin's best score across venues), and
  `costDrag = max(0, 1 − routedCostBps/25)`. Breadth and conviction lead because
  they decide whether the vault can act at all; feed interest and cost order what
  clears that bar.
- **Requires a tradeable venue.** The coin must have at least one live, priced,
  non‑stale venue to route to.
- **Add‑only.** Vaults are never retired. A track record starts at its listing
  date, so dropping a vault whose coverage dipped would destroy real history and
  let the survivors flatter themselves by survivorship. A vault that loses its
  cohort just marks flat until the wallets return.

---

## 7. The consensus signal

This is the core. `consensus_target(positions, previous_allocation, ...)` turns
the cohort's positions on one coin into a target allocation in `[-1, +1]`.

### 7.1 One wallet, one weighted vote per coin — capped

Before voting, each wallet's positions are capped to its **top
`PURP_WALLET_MAX_VOTES` (default 3)** by conviction (`eligible_cohort_positions`),
then normalized into one total portfolio vote budget. A 5% side position cannot
speak as loudly as an 80% core position, and three positions cannot create three
full-strength votes.
This is load‑bearing, not a tuning knob. The seeded set contains market‑neutral
**basis books** — one wallet is short 169 coins at ~1% of equity per leg — and
the weighting only spans 1.0×–1.75× on conviction. Uncapped, those books would
cast the overwhelming majority of all votes and every vault would track hedge
legs rather than views. Capping the footprint makes a wallet speak with its real
convictions.

### 7.2 Vote weight

Each surviving position casts a **direction** (`+1` long / `−1` short) with weight:

```
weight = (coinCopyability / 100)²
       · statisticalConfidence
       · portfolioCommitment
       · independenceFactor
       · visibilityConfidence
       · freshness
       · leverageSafety
```

`leverageSafety` penalizes excessive leverage and short liquidation distance.
`visibilityConfidence` is reduced when Purp sees a same-coin spot hedge; unknown
external hedges keep even apparently clean positions below perfect confidence.
Freshness decays from the latest source fill with a floor for intentional
long-duration positions.

### 7.3 Aggregation and gates

```
clusterVote     = weighted direction within one behavioral cluster
effectiveVoices = (Σ clusterWeight)² / Σ clusterWeight²
raw             = 10%-trimmed weighted mean(clusterVote)
interval        = raw ± 1.645 · weightedStandardError
target          = clamp(raw, -1, +1)
```

Wallets with near-identical signed portfolio vectors across at least two assets
are collapsed into one behavioral cluster. `effectiveVoices` therefore measures
independent strategy breadth rather than wallet count. The API also reports the
ordinary weighted mean and weighted median for model comparison. The raw target
is then passed through gates that can
force it to **cash (0)**:

| Gate | Condition | Reason |
|---|---|---|
| Breadth | `effectiveVoices < min_effective_voices` (**3.0**) | `insufficient_effective_voices` |
| Entry deadzone | flat, and `|target| < entry_threshold` (**0.12**) | `inside_entry_deadzone` |
| Exit deadzone | positioned, and `|target| < exit_threshold` (**0.08**) | `inside_exit_deadzone` |
| Weak reversal | positioned, flipping sign, and `|target| < entry_threshold` | `reversal_not_decisive` |
| Uncertainty | the 90% interval spans zero | `uncertainty_spans_zero` |
| Cost | estimated edge does not clear crossing cost | `edge_below_cost` |

The entry/exit split is **hysteresis**: it takes a stronger signal (0.12) to open
than to stay in (0.08), so the vault doesn't churn in and out around a marginal
reading. A reversal must clear the higher entry bar to flip.

**There is no directional gate.** Nothing biases the vault long or short — the
sign of `raw` is whatever the cohort's weighted votes produce. That is the point
of it being agentic.

### 7.4 Marking to market

Once the target is known, `route_venue` picks the venue with the cheapest modeled
crossing for that coin:

```
executionCostBps = spread_bps / 2 + 2      # half-spread to the touch + ~2bp impact
```

Cheapest wins; deeper book breaks ties; stale or unpriced venues are refused
(marking against a stale price would invent a return). `mark_paper_vault` then
advances the record from the previous snapshot:

```
priceReturn   = currentPrice / previousPrice − 1
grossNav      = prevNav · (1 + prevAllocation · priceReturn)
fundingCost   = prevNav · prevAllocation · annualizedFunding · elapsedHours / (365·24)
executionCost = prevNav · |target − prevAllocation| · executionCostBps / 10000
NAV           = grossNav − fundingCost − executionCost
holdNav       = prevHoldNav · (1 + priceReturn)          # buy-and-hold baseline
```

Key points:
- **The previous allocation earns this period's move** — a position taken now
  starts earning next tick, which is realistic.
- **Funding is signed**: a short earning positive funding *gains*. This is why an
  all‑short book can show NAV rising even as price is flat — and the caveat that
  those may be hedge legs whose spot side we can't see.
- **Turnover costs** are charged only on the *change* in allocation.
- `holdNav` is the honest benchmark the marketplace's "vs hold" compares against.

A coin absent from a wallet's latest observation is treated as **flat** — old
positions are never carried forward.

---

## 8. Execution — how a real trade would be placed

The vault signal above is simulation. Real orders go through a **separate,
default‑off control plane** (`services/execution.py`, `api/routes_execution.py`).
Understanding it matters because it is where vault allocations *would* be sent.

### 8.1 The agent brings the opinion; Purp sizes and vetoes

Purp is not the alpha model on the execution path. A client (an agent, or in
future a vault) supplies a `side` and a `signal_confidence` in `[0, 1]`, plus a
risk policy. `build_agent_plan` sizes the position from two independent caps and
takes whichever binds:

```
positionCap = equity · max_position_pct                    # flat exposure ceiling
riskCap     = equity · risk_budget_pct / stop_distance_pct  # stop-loss budgeting
notional    = min(positionCap, riskCap) · signal_confidence
```

### 8.2 Seven checks — all must pass

The plan is approved only if every check passes; any failure ⇒
`rejected_by_policy`:

`leverage` · `fresh_data` · `execution_confidence` · `execution_score` (venue
quality floor) · `slippage` (must fit the visible book and budget) · `funding`
(absolute annualized cap) · `position_cap`.

**Unknown data fails closed.** A missing slippage/funding/score doesn't skip its
check — it fails it. A market Purp can't measure is one it won't trade.

### 8.3 Account limits only tighten

`create_execution_intent` re‑checks against the account: the client's
`max_leverage` is clamped down to the account's, never up. On top: per‑account
notional, a **portfolio** cap counting `max(reconciled exposure, pending reserved
notional)` so in‑flight orders can't be double‑spent, account status, and a
**kill switch**. Then the global `PURP_EXECUTION_ENABLED` gate. Only if all pass
is an order submitted.

### 8.4 The order

Orders are always **IOC** (immediate‑or‑cancel — they never rest), signed by the
venue SDK:
- **Hyperliquid** via the official SDK, optional builder fee, against
  `owner_address`.
- **Lighter** via its zk SDK with integer size/price conversion and integrator
  fee approval checks.

Fills are pulled back and reconciled (`sync_*_intent`). A daily‑loss breach in
`reconcile` **auto‑trips the kill switch** — the one place Purp acts on its own,
and it only acts to *stop* trading.

### 8.5 The gap: signal → order

Today nothing writes a vault's `target_allocation` into an `ExecutionIntent`. The
shapes already line up — a signed `[-1, +1]` allocation is exactly a `side` (its
sign) plus a `signal_confidence` (its magnitude) — so wiring consensus into
execution is a translation, not a redesign. Until it's built and
`PURP_EXECUTION_ENABLED=true` with funded accounts, vaults remain paper.

---

## 9. What a vault deliberately does **not** do

- **No deposits, no pooled capital.** Paper vaults hold no user funds.
- **No leverage.** Positions are marked at 1×; allocation magnitude is exposure
  as a fraction of NAV, never borrowed.
- **No carried‑forward positions.** A coin missing from the latest observation is
  flat.
- **No backfilled history.** Scores and NAV begin at first observation only.
- **No directional override.** The cohort's verdict stands; we fix *who votes and
  how much*, never the output.

### Known blind spot

Purp reduces a vote when same-account Hyperliquid or Lighter spot balances reveal a same-coin hedge,
and it assigns a less-than-perfect base confidence to exposures because external
hedges remain unknowable. A short perp hedged on another venue can still look
bearish here. The UI reports this as exposure visibility rather than pretending
the position is certainly directional.

---

## 10. Configuration reference

| Variable | Default | Meaning |
|---|---|---|
| `PURP_WALLET_DISCOVERY_ENABLED` | `true` | Rebuild the multi-venue candidate roster every six hours. |
| `PURP_WALLET_DISCOVERY_LIMIT` | `76` | Total roster cap. |
| `PURP_WALLET_DISCOVERY_LIGHTER_LIMIT` | `16` | Lighter allocation; the remainder is Hyperliquid. |
| `PURP_WALLET_DISCOVERY_LIGHTER_INCUMBENT_SHARE` | `0.75` | Lighter seats retained for forward evidence while the remainder rotates. |
| `PURP_WALLET_LIGHTER_LOG_PAGES` | `2` | 100-row Explorer pages per account/pass; incomplete windows are not scored. |
| `PURP_WALLET_SEED_FILE` | — | Optional static Hyperliquid fallback when discovery is disabled. |
| `PURP_WALLET_SEED_ADDRESSES` | — | Comma‑separated addresses, merged with the file. |
| `PURP_WALLET_AUTO_COLLECT` | `true` | Run the collection loop on startup. |
| `PURP_WALLET_COLLECT_INTERVAL_SECONDS` | `1800` | Pass cadence. |
| `PURP_WALLET_EVENT_STREAM` | `true` | Run rotating low-latency user-fill subscriptions. |
| `PURP_WALLET_EVENT_STREAM_MAX_USERS` | `10` | Active user subscriptions; clamped to Hyperliquid's per-IP ceiling. |
| `PURP_WALLET_EVENT_STREAM_ROTATE_SECONDS` | `60` | Time before rotating to the next wallet batch. |
| `PURP_WALLET_EVENT_TICK_MIN_SECONDS` | `30` | Coalesce event bursts before appending another vault mark. |
| `PURP_WALLET_MIN_OBSERVATIONS` | `24` | Minimum forward equity observations; never counted as trade episodes. |
| `PURP_WALLET_MIN_TRADE_EPISODES` | `20` | Completed open-to-close/reversal episodes required. |
| `PURP_WALLET_MIN_ACTIVE_DAYS` | `14` | Minimum distinct active days. |
| `PURP_WALLET_MIN_ASSETS` | `3` | Assets required for global qualification; specialists remain coin-scoped. |
| `PURP_WALLET_COPY_EXECUTION_COST_BPS` | `8` | Conservative copied-episode round-trip cost. |
| `PURP_WALLET_SIGNAL_FRESHNESS_HALF_LIFE_HOURS` | `24` | Latest-fill freshness half-life. |
| `PURP_WALLET_CLUSTER_SIMILARITY` | `0.92` | Behavioral position-vector clustering threshold. |
| `PURP_WALLET_MAX_VOTES` | `3` | Top‑conviction positions a single wallet may vote with. |
| `PURP_VAULT_MAX_COUNT` | `10` | Vault slots; fill with best‑covered coins, never retired. |
| `PURP_EXECUTION_ENABLED` | `false` | Master switch for placing real orders. |
| `PURP_EXECUTION_NETWORK` | `testnet` | `testnet` or `mainnet`. |

Per‑vault signal knobs (`paper_vaults`): `entry_threshold = 0.12`,
`exit_threshold = 0.08`, `min_effective_voices = 3.0`. Cohort gates
(`wallet_cohorts`): `min_skill_score = 50`, `min_trade_episodes = 20`,
`min_active_days = 14`, `min_observations = 24`. Listing fees
default to **10% performance / 2bp execution** (paper‑modeled only; nothing is
charged).

---

## 11. Lifecycle at a glance

```
discover accounts ─▶ observe fills/state ─▶ reconstruct independent episodes ─▶ score copyability ─▶ cohort
     │                                                                │
     ▼                                                                ▼
pick covered coins ──▶ create up to 10 vaults ──▶ each tick:  consensus vote
                                                              (capped, gated)
                                                                    │
                                     route to cheapest venue ◀──────┤
                                                 │                   │
                                                 ▼                   ▼
                                       mark NAV vs hold      target allocation
                                       (funding+costs)                │
                                                                      ▼
                                                        [ not yet wired ]
                                                        ExecutionIntent ─▶ IOC order
                                                        (sized, 7 checks, account
                                                         limits, kill switch)
```

## 12. Operational notes

- **Nothing trades until accounts are discovered or seeded.** Zero tracked accounts ⇒ every vault
  marks flat at NAV 100 while `/marketplace/strategies` looks alive. Check
  `tracked_wallets` first when a vault never leaves cash.
- **Qualification is intentionally slow.** A wallet cannot vote until it has at
  least 20 completed forward episodes over 14 active days and its copy-alpha
  lower confidence bound is positive. The vault can therefore remain in cash
  for weeks after a fresh deployment; that is evidence discipline, not an outage.
- `POST /jobs/wallet-intelligence-once` (admin token) runs a pass immediately and
  returns `seeded`, `wallets_observed`, `fills_recorded`, `vaults_live`,
  `covered_coins`, `errors`.
- `POST /jobs/purge-presignal-vault-history` (admin token) drops any vault marks
  recorded *before* the first wallet observation — the no‑signal flat period that
  otherwise shows as phantom outperformance. It refuses to run before any
  observation exists.

See also [OPERATIONS.md](OPERATIONS.md) for deploy/runbook detail and
`contracts/robinhood-vaults/` for the (separate, unaudited, not‑yet‑wired)
on‑chain custody contracts.
