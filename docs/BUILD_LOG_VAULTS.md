# Build log — Agent Vaults go live

**Span:** 2026-07-17 → 2026-07-18 · **Commits:** `6b2e453` … `993cd7b` (24)
**Companion doc:** [VAULTS.md](VAULTS.md) — how the vaults work, in detail.

---

## Where this started

Three paper vaults existed — BTC, ETH, SOL — hardcoded, listed, and rendering on
the site. None had ever taken a position. The cause was one line of state:
`tracked_wallets` was empty, so there was no cohort to copy, so
`consensus_target` returned cash on every tick and NAV sat at 100 forever while
the marketplace page looked perfectly alive.

Goal for the session: get them actually trading on paper, on coins chosen from
the feed, routed to whichever venue is cheapest.

---

## 1. The vault universe (`6b2e453`)

The ask was "10 vaults, one ticker each, the ones with the most potential from
the feed." That could not be taken literally, and the reason shaped the design:

**A coin only has a signal if skilled wallets actually hold it.** Ranking by feed
heat alone would have listed hot coins no tracked wallet trades, and each would
have forward-recorded a permanently flat NAV. So selection is **coverage-gated**:
rank by feed potential, but only among coins the cohort covers.

```
potential = 0.35·breadth + 0.30·conviction + 0.20·feedInterest + 0.15·costDrag
```

Breadth and conviction lead because they decide whether the vault can act at all;
feed interest and execution cost order what clears that bar.

Other decisions baked in here:

- **Venue routing by best execution** — cheapest modeled crossing
  (`spread/2 + 2bp`), ties broken on book depth, stale/unpriced venues refused
  outright (marking against a stale price invents a return).
- **Add-only vaults.** A track record starts at its listing date, so retiring a
  vault whose coverage dipped would destroy real history *and* let the survivors
  flatter themselves by survivorship.
- **Positions resolved once per pass**, not per vault. The old path re-read every
  member's rows N times over.

## 2. What the wallet data actually said

The ranked research set (`c4bb6ec`, 100 wallets) was already in the repo. Two
passes over it changed the design materially.

**24 of the 100 are market makers** — two at 48,000 fills/day. At a 30-minute
snapshot cadence their position is *inventory, not a view*. Dropped, leaving 76
seeds. The research report had independently reached the same conclusion.

**Then the live probe found something worse.** Reading all 76 wallets' real
positions:

| finding | number |
|---|---|
| funded wallets | 54 of 76 |
| currently positioned | 48 |
| distinct coins held | 177 |
| one wallet short across… | **169 coins**, ~1% of equity each |
| wallets ≥8 coins at ≥80% short | 10, contributing **56%** of all shorts |

Those are **market-neutral basis books**, not directional views. And the
consensus weighting could not tell the difference: it counts one vote per wallet
*per coin*, and conviction only spans 1.0×–1.75×, so a 169-coin book outvoted a
focused trader 169-to-2.

A conviction floor did not fix it — at a 10% floor the books still cast 68% of
votes. The split explains why: wide books hold a median 1.37% of equity per leg
versus 58% for focused wallets, but they hold **836 positions against 89**. It
was a vote-count problem, not a weighting one.

**Fix: `PURP_WALLET_MAX_VOTES=3`** — each wallet votes with its top-3 conviction
positions only. Effect: 86 "covered" coins collapse to **6 honest ones**.

> **Open blind spot.** Every eligible coin leaned short, and that held even when
> restricted to the 29 focused wallets. If those shorts are the perp leg of
> spot-vs-perp basis trades, copying them collects the funding while carrying the
> delta the original trader hedged away. Perp data alone cannot distinguish a
> hedged short from a bearish one — the forward record is what will tell them
> apart.

**Design principle confirmed by the user:** no directional gates. A long-only
mode was offered and declined — *"they should be decided on the real time based on
the market… it's agentic perp trading for a reason."* Fix who votes and how much;
never override the verdict.

## 3. The bug that blocked everything (`95bf4f1`)

After seeding, production still reported **zero wallets** for ~30 minutes. The
Railway variable was set correctly and the file was in the image. The fault was
mine:

```python
for base in (here.parents[1], here.parents[3]):   # ← IndexError
```

`parents[3]` assumes a repo checkout (five levels deep). The container puts the
module at `/app/app/config.py` — **three** parents. Worse, building both
candidates as a *tuple* evaluated `parents[3]` eagerly, so it raised before the
loop could try `parents[1]`, which would have resolved the file correctly.

It was invisible because the wallet loop catches `Exception`, logs, and sleeps 30
minutes. From outside: zero wallets, no error, forever.

**Why my verification missed it:** I tested "resolves from an unrelated cwd" and
declared it cwd-independent — but I varied the *working directory* while the file
stayed at its deep local path. The variable that mattered was the file's **depth**,
and the deployed layout was the one case I never tried. The fix walks ancestors so
depth stops mattering, and the lookup moved to a module-level helper so layouts can
be tested directly. Verified by rebuilding the container layout and resolving the
real file: 76 seeds found.

## 4. Cleaning the record (`3a0925c`)

The three legacy vaults had ticked for ~17h with no cohort, marking flat while the
market fell — which the marketplace reported as **+1.3% to +2.4% vs hold with 0%
drawdown**. Performance no strategy produced, and permanent.

Added a one-time, admin-gated purge cutting at the **first wallet observation**
(not a vault allowlist — that's the moment a consensus could first exist). It
refuses to run before that observation exists, so a deploy whose seeds failed to
load cannot wipe real history. Ran against production: **81 rows deleted**, and the
cards flipped from a fictional +1.9% to an honest −0.95% (in cash, lagging a rising
market).

## 5. UI rebuild

| commit | change |
|---|---|
| `b63c3d2` | Vaults copy adopts the feed's terse desk voice; mono micro-labels |
| `8898ea2` | Detail page rebuilt around **the position**, not summary tiles |
| `b142e57` | Index becomes one dense sortable table |
| `50cf4ae` | Pre-IPO folded into the Feed as a tab; Execution hidden from nav |
| `6a81615` | Price chart fetches **real Hyperliquid OHLC** (falls back to tick prices) |
| `56b5aca` | Rendered as actual **candlesticks** (custom Recharts shape) |
| `69a9217` | Text loading states → spinner |
| `2b01e52` | One shared navbar for landing + app |
| `196c427` | Mobile: navbar gaps, table columns drop by breakpoint |

Notable calls:

- **Only the price chart could be sourced externally.** Positioning and
  vault-vs-hold are proprietary — no external source knows what a vault decided.
  A TradingView *embed* was rejected because it can't overlay the entry line, maps
  tokenized equities to the wrong instrument, and doesn't list the pre-IPO names.
- **Entry line is derived**, not stored: only added exposure moves it; trimming
  holds it; a flip or move to cash resets it. Stepped onto the denser candle grid
  by per-candle lookup.
- **Candle interval widens with range** (1D→1h, 7D→4h, 30D/All→1d) so the count
  stays readable instead of smearing.

## 6. The performance crisis

The detail page started failing with *"Couldn't reach the server."* The backend was
fine — the endpoint took **20–32 seconds**. Root cause was again unbounded growth:
the wallet tables gain rows every 30-minute pass and were never pruned.

| commit | fix | measured |
|---|---|---|
| `63acb4c` | `latest_scores` loaded **every** score row ever written → max-timestamp join; `strategy_drivers` ran ~3 queries **per member** → batched | 22s → 3s |
| `b2344d4` | Janitor prunes the wallet tables | leaderboard 8s → 1s |
| `2ffe88d` | 30s response cache | repeat loads → **0.24s** |
| `21862cd` | 5-min TTL + 30s client timeout | warm cache normal; cold miss loads instead of aborting |

Benchmark on 11k rows/table: `latest_scores` **7ms**, `strategy_drivers` **24ms**.

**The actual UX trigger** was found last, in the frontend: `DEFAULT_TIMEOUT_MS =
10000`. A cold load during background-job contention crossed 10s and the
`AbortController` cancelled it — reported as the server being down while it was
alive and answering.

### Retention design (`b2344d4`)

- **`wallet_scores`** → keep only the latest per wallet. Purely derived, only the
  newest is ever read. Safe, and it shrinks the table `latest_scores` scans.
- **`wallet_snapshots` / `wallet_position_snapshots`** → trailing window
  (`PURP_WALLET_HISTORY_DAYS`, default 120) with a **hard floor** at
  `wallet_min_observations`, so scoring can never starve. Chosen generous because
  longevity scoring already saturates at 90 days; currently prunes nothing, so it
  only caps future growth.

---

## Bugs caught by browser verification

Every one of these passed typecheck and would have shipped:

| bug | symptom |
|---|---|
| `-0 >= 0` is `true` in JS | drawdown rendered **red "+0.0%"** — a loss reading on a vault with no loss |
| Naive UTC timestamps parsed as local | *"Updated 7h ago"* for a mark taken 1h earlier (`parseApiTime` already existed for exactly this) |
| `useMemo` placed after an early `return` | Rules-of-Hooks violation → **blank page** |
| `cn` without tailwind-merge | inline spinner rendered at **32px instead of 16px** |
| `dark:text-black` on a near-black pill | **invisible label** for anyone with OS dark mode |
| stray `app/` dir created at repo root | would have been committed |
| hero hardcoded `calc(100vh-49px)`, navbar is 53px | landing scrolled **4px** with nothing to scroll to |

---

## Configuration added

| variable | default | meaning |
|---|---|---|
| `PURP_WALLET_SEED_FILE` | `app/data/vault_seeds.txt` | 76 curated wallets |
| `PURP_WALLET_MAX_VOTES` | `3` | positions one wallet may vote with |
| `PURP_VAULT_MAX_COUNT` | `10` | vault slots |
| `PURP_WALLET_HISTORY_DAYS` | `120` | trailing window for wallet observations |

---

## Open items

1. **Signal → execution is still not wired.** Nothing turns a vault's
   `target_allocation` into an `ExecutionIntent`. The shapes line up — a signed
   `[-1,+1]` allocation is exactly a `side` plus a `signal_confidence` — so it's a
   translation, not a redesign. Vaults remain paper until it exists and
   `PURP_EXECUTION_ENABLED=true`.
2. **The hedged-short blind spot** (§2). The forward record is the test.
3. **Free-tier floor.** Queries are optimised and cached; the residual latency on a
   cold miss is one small Postgres shared by the API and three background jobs,
   plus a service that sleeps. Durable fix is a paid tier — a spend decision.
4. **Candle coverage.** Crypto coins get real OHLC; tokenized-equity and pre-IPO
   names fall back to tick prices until per-venue candle sources are added.
5. **Rotate `PURP_ADMIN_TOKEN`** — it was pasted into chat during the session.

---

## Closing state

76 wallets seeded and scoring; vaults trading on paper with real positions; detail
page at ~0.24s warm; storage growth capped; UI consistent across the site.
