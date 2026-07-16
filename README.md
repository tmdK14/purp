# purp.win

A **Dexscreener-style screener for perpetual-futures markets** that ranks markets
by *objective trading conditions* instead of just listing them. It answers one
question:

> **Which perp market is worth watching or trading right now, and why?**

This is a **market-intelligence and ranking layer** — **not** a trading bot, **not**
a price-prediction tool, and **not** financial advice.

## Product direction (v1): mobile-first intelligence feed

The homepage (`/`) is **not** a search-first dashboard. It is a **mobile-first Hot
Opportunities feed** built for Solana/Hyperliquid-style perp traders who mostly
trade on a phone. Opening the site immediately answers:

> **What is hot right now, why is it hot, and what is the risk?**

- **Hot Right Now feed** — ranked opportunity cards (rank, symbol, venue, price,
  Opportunity + Quality scores, *why it's hot*, 2–4 metric pills, a risk summary,
  status tags, and a one-tap **View Breakdown**). No searching to find value.
- **Intelligence header + regime strip** — markets scanned, hot now, crowded
  longs/shorts, OI expansion, thin-liquidity warnings.
- **Opportunity buckets** — Hot Right Now · Cleanest · OI Expansion · Crowded
  Longs · Crowded Shorts · High Risk, generated from existing scores/tags.
- **Ranking** = `0.70·interest + 0.20·quality + 0.10·data_reliability`, with
  penalties (low quality, wide spread, missing metrics) and exclusions (dead
  markets; extreme thin liquidity only surfaces under *High Risk*).
- **Market detail** leads with the intelligence summary, *why this is hot*, a
  **risk panel**, and a **same-asset venue comparison** — charts come last.
- **Responsive**: card feed on mobile (the dense screener table does not even
  mount); on desktop the feed sits on top and the full screener table follows.
- **Dark trading-terminal** styling; copy stays descriptive (hot / clean /
  crowded / OI expansion) — never buy/sell/long/short-now.

The full screener still exists for power users, but it is **below** the feed, not
the first impression.

## Product direction (v2): trade routing + venue comparison

V1 answers *"what is hot?"*. V2 answers *"where should I trade it?"* — without
becoming an exchange or custodying funds. Purp sits **above** venues and routes
the trader to the cleanest external venue to act.

```
V1: Purp tells me what is hot.
V2: Purp tells me where to trade it.        ← this phase
V3: Purp lets me execute it.                (not built yet)
V4: Purp routes the trade for me.           (not built yet)
```

The market-detail page is restructured so **routing intelligence sits above the
charts**:

1. **Intelligence summary** — why it's hot, quality / interest / risk scores.
2. **Best venue panel** — the single cleanest venue to trade this asset right now,
   by **Execution Score**, with a one-tap path to the venue's market page.
3. **Venue comparison** — every venue carrying the same base asset, ranked
   (Exec score · spread · funding · OI · volume · risk · trade link). Table on
   desktop, cards on mobile.
4. **Execution preview** — a *pre-trade intelligence panel* (not an order ticket):
   estimated-slippage note, funding/liquidity/crowding conditions, and honest
   warnings before you route out.

Every venue option carries a **confidence flag**: when its execution score rests
on thin data — stale, missing order book, incomplete fields, or a single venue with
nothing to compare against — the UI shows *"Verify before routing"* instead of
presenting the number as authoritative. Trade links are **verified** deep links
where the venue publishes a stable market-URL format (Hyperliquid, Bybit, OKX,
dYdX, Bitget, Aster, Lighter, Binance); venues without one fall back to *"Open
venue"* rather than a fabricated link.

**Execution Score** (new, distinct from quality/interest) answers *"which venue is
cleanest to place this trade on right now?"*:

```
35% liquidity · 20% spread · 15% depth · 10% funding sanity · 10% quality · 10% data reliability
```

with penalties for **stale data** (heavy — frozen data never routes a live trade),
**missing order book** (mild), and **extreme funding**. Spread and depth are ranked
*relative to the other venues for that asset*, since that is the routing question.
Missing inputs reweight safely; venues with no link are shown as
*"Trade link unavailable"*, and stale venues warn *"verify on venue"* before linking.

**No custody, no API keys, no live order placement** in this phase — Purp generates
external venue **deep links** (opening in a new tab) and the foundation for real
execution later. Same-asset markets are grouped by a **canonical base asset**
(`hyperliquid:SOL-PERP`, `bybit:SOLUSDT`, `okx:SOL-USDT-SWAP` → `SOL`).

Opportunity cards (feed) gain a compact **Trade** action that routes to the
asset's **best venue** (batch-resolved once via `/markets/best-venues`, so a
50-row feed makes one extra request, not 50), falling back to the row's own venue
when no best-venue entry is available. When the best venue differs from the row's,
the action shows that venue's name so routing away is never a surprise. The row
click still opens the **breakdown** (detail page).

## What it does

Every market gets two headline scores, computed **cross-sectionally** (percentile
ranked against the whole collected universe, so BTC and a microcap alt are scored
fairly):

| Score | Meaning | Driven by |
|-------|---------|-----------|
| **Market Quality** | How clean / tradable the market is | tight spread, deep book, healthy volume, stable mark/index, neutral funding, data reliability |
| **Opportunity / Interest** | Whether something interesting is happening *now* | OI expansion, volume spikes, funding distortion, basis divergence, volatility expansion |

This produces a 2×2:

- **High Quality + High Interest** → best markets to watch
- **High Quality + Low Interest** → safe but boring
- **Low Quality + High Interest** → spicy but risky
- **Low Quality + Low Interest** → ignore

Each market also gets **status tags** (`Hot`, `Clean`, `OI Expansion`, `Crowded
Longs/Shorts`, `Thin Liquidity`, `Basis Divergence`, `Wide Spread`, `Dead Market`,
…) and a **plain-English explanation** of *why* it scored the way it did.

## Architecture

```
purp/
  apps/
    api/                  FastAPI backend (Python)
      app/
        main.py           app + /health + /jobs/collect-once
        config.py         env-driven settings (PURP_* vars)
        database.py       SQLModel engine (SQLite -> Postgres/Timescale portable)
        models.py         venues, markets, *_snapshots, metric_scores, alerts
        schemas.py        Pydantic response models
        api/              routes_markets / routes_venues / routes_alerts
        collectors/       base adapter + binance + bybit (the "router" layer)
        services/         metrics, scoring, explanations, normalizer, queries, fallback
        jobs/             collect_snapshots.py (collector + simple scheduler)
        tests/            metric + scoring unit tests
    web/                  Next.js 14 + TypeScript + Tailwind frontend
      app/                hot opportunities feed (/) + market detail (/markets/detail?id=…)
      components/         market-table, filters, score-badge, status-tags, charts
      lib/                api client + types + formatters
  packages/shared/        shared constants (tags, score tiers, venue roadmap)
  docker-compose.yml      optional Postgres/Timescale + api + web
  .env.example
```

**Connector / router design.** Each venue is a `BasePerpAdapter` plugin that
normalizes its API into one internal shape (`NormalizedSnapshot`). The rest of the
system never sees venue-specific payloads, so adding **OKX / Hyperliquid / Drift /
dYdX** later is just a new adapter — no changes to scoring, storage, or the UI.

## Data flow

```
collectors (Binance, Bybit)
   -> normalizer (derive basis, spread, imbalance; write snapshots)
   -> scoring (percentile-rank the whole universe; reweight if data missing)
   -> explanations (reason strings + status tags + alerts)
   -> Postgres/SQLite
   -> FastAPI  ->  Next.js screener
```

## Prerequisites

- Python 3.11+ (tested on 3.14)
- Node.js 18+ (tested on 24)

## Run the backend

```bash
cd apps/api
python -m venv .venv
# Windows: .\.venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000
```

- Health check: <http://localhost:8000/health>
- Interactive API docs: <http://localhost:8000/docs>

The database tables are auto-created on startup (SQLite file `purp.db` by default).

## Trigger data collection

The database starts empty — collect at least once before the screener shows data.

**Option A — HTTP (dev convenience), also wired to the UI "Refresh data" button:**

```bash
curl -X POST http://localhost:8000/jobs/collect-once
```

**Option B — CLI, one pass:**

```bash
cd apps/api
python -m app.jobs.collect_snapshots
```

**Option C — CLI, simple scheduler (collect every 60s):**

```bash
python -m app.jobs.collect_snapshots --loop 60
```

Run the collector repeatedly to build history — OI change, volume change, realized
volatility and the time-series charts all improve as snapshots accumulate.

## Run the frontend

```bash
cd apps/web
npm install
npm run dev
```

Open <http://localhost:3000>. Set `NEXT_PUBLIC_API_BASE_URL` if the backend is not
on `localhost:8000`.

## Deploy the frontend to Cloudflare Pages (Wrangler)

The frontend is a **static export** (`output: "export"` → `apps/web/out/`), so it
deploys to Cloudflare Pages as plain static assets — no edge adapter, no server
runtime. All data is fetched client-side, so the deployed site needs a **publicly
reachable backend URL** baked in at build time.

> **Backend hosting:** Cloudflare Pages cannot run the FastAPI backend. Host the API
> somewhere public (Render, Railway, Fly.io, a VM, etc.) over HTTPS, then point the
> build at it. Without a reachable API the deployed site renders but shows an error
> state.

**One-time auth** (opens a browser; or set `CLOUDFLARE_API_TOKEN`):

```bash
cd apps/web
npx wrangler login
```

**Build and deploy:**

```bash
cd apps/web
npm run pages:deploy   # = next build && wrangler pages deploy out
```

The production API URL is pinned in **`apps/web/.env.production`**
(`NEXT_PUBLIC_API_BASE_URL=https://purp-api-production.up.railway.app`), which
`next build` loads automatically — so you no longer need to prefix the build with
the env var. To point at a different backend, edit that file (or override it for a
one-off build, e.g. `NEXT_PUBLIC_API_BASE_URL=https://other.example.com npm run pages:build`).

> ⚠️ **Footgun:** `NEXT_PUBLIC_*` is inlined at build time. If the var is *unset*
> the bundle silently falls back to `http://localhost:8000`, and the deployed site
> then tries to fetch from each *visitor's own* machine — which Chrome surfaces as a
> scary "wants to access other apps and services on this device" (Private Network
> Access) prompt and no data loads. `.env.production` exists specifically to prevent
> this. After any build, sanity-check with `grep -rl localhost:8000 out` (should be
> empty).

The first deploy creates the `purp-win` Pages project (accept the prompt or
pre-create it in the Cloudflare dashboard). `wrangler.toml` already sets
`pages_build_output_dir = "out"`.

Convenience scripts (`apps/web/package.json`):

- `npm run pages:build` — static build into `out/`
- `npm run pages:preview` — serve the build locally via `wrangler pages dev out`
- `npm run pages:deploy` — build + `wrangler pages deploy out`

### Continuous deployment from GitHub (recommended)

Manual `wrangler` deploys from a laptop are the main source of the localhost
footgun above (an unset env var ships a broken bundle). Connecting the Pages
project to the GitHub repo removes that: every push to `main` builds and deploys in
Cloudflare's CI with a known-good, pinned environment.

One-time setup in the **Cloudflare dashboard → Workers & Pages → Create → Pages →
Connect to Git**:

1. **Repository:** select `devrilled/purp`. Production branch: `main`.
2. **Build settings:**
   - **Framework preset:** Next.js (Static HTML Export)
   - **Root directory:** `apps/web`
   - **Build command:** `npm run pages:build`
   - **Build output directory:** `out`
3. **Environment variables (Production + Preview):**
   - `NEXT_PUBLIC_API_BASE_URL = https://purp-api-production.up.railway.app`
   - `NODE_VERSION = 20` (or newer)
   - Setting it in the dashboard is belt-and-suspenders alongside the committed
     `.env.production`; either alone is sufficient.
4. **Save and deploy.** Cloudflare builds on every push to `main` and gives every PR
   a preview URL.

> **Watch the build command for typos.** Cloudflare runs it verbatim in `/bin/sh`;
> a slip like `nmp run pages:build` fails with `nmp: not found` (exit 127) at the
> build stage *after* a successful clone + install, so it looks like a real build
> error. Check the **Build command** field reads exactly `npm run pages:build`.

This project's `purp-win` Pages project is now Git-connected (it kept the same
`purp-win.pages.dev` URL — no separate project or custom-domain migration was
needed). Cloudflare's CI uses Node 22 by default, which is fine. With Git
integration the local `npm run pages:deploy` flow is only needed for out-of-band
hotfixes — normal releases are just `git push`.

**CORS:** add your Pages URL (e.g. `https://purp-win.pages.dev`) to the backend's
`PURP_CORS_ORIGINS` so the browser is allowed to call the API.

## Environment variables

See [`.env.example`](.env.example). Backend vars are prefixed `PURP_`:

| Var | Default | Purpose |
|-----|---------|---------|
| `PURP_DATABASE_URL` | `sqlite:///./purp.db` | DB URL (Postgres/Timescale-portable) |
| `PURP_ENABLED_VENUES` | `binance,bybit` | enabled connector slugs |
| `PURP_MAX_MARKETS_PER_VENUE` | `40` | markets per venue per pass |
| `PURP_HTTP_TIMEOUT_SECONDS` | `30` | collector HTTP timeout |
| `PURP_CORS_ORIGINS` | `localhost:3000,…` | allowed CORS origins |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | backend URL for the browser |

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | service status |
| GET | `/venues` | configured venues |
| GET | `/markets/opportunities` | **ranked Hot-Right-Now feed** (`bucket`, `limit`) — each item carries `main_reason`, `risk_summary`, `risk_level`, `metric_pills`, `tags` |
| GET | `/markets/regime` | market-regime summary (markets scanned, hot, crowded longs/shorts, thin liquidity, OI expansion) |
| GET | `/markets` | full screener (filters: `venue`, `asset`, `min_quality`, `min_interest`, `market_type`, `hide_dead`, `sort_by`) |
| GET | `/markets/top` | top ranked markets (`limit`, `sort_by`) |
| GET | `/markets/{id}` | market detail (`id` = numeric id or `venue:symbol`, e.g. `binance:SOLUSDT`; the web UI links here as `/markets/detail?id=…`) |
| GET | `/markets/{id}/metrics` | price + volume time series |
| GET | `/markets/{id}/score` | quality/interest score history |
| GET | `/markets/{id}/funding` | funding-rate history |
| GET | `/markets/{id}/open-interest` | OI (USD) history |
| GET | `/markets/{id}/orderbook` | recent order-book snapshots |
| GET | `/agent/capabilities` | **(agent phase 1)** discover the typed autonomous-client contract and safety invariants |
| GET | `/agent/markets` | **(agent phase 1)** machine-readable opportunity feed with execution confidence and warnings |
| POST | `/agent/markets/{id}/plan` | **(agent phase 1)** deterministic sizing + policy validation + monitoring contract; never places an order |
| POST | `/wallets/hyperliquid/{address}/collect` | **(agent phase 2, admin)** append a public wallet/account-position observation |
| GET | `/wallets/leaderboard` | **(agent phase 2)** forward-observed wallet skill leaderboard |
| POST | `/cohorts` | **(agent phase 2, admin)** define a wallet cohort |
| POST | `/paper-vaults` | **(agent phase 2, admin)** create a forward-only consensus paper vault |
| POST | `/paper-vaults/{id}/tick` | **(agent phase 2, admin)** mark and rebalance a paper vault without lookahead |
| GET | `/paper-vaults` | **(agent phase 2)** public paper-vault state and performance |
| POST | `/execution/accounts` | **(agent phase 3, admin)** register a pre-approved user agent account by external secret reference |
| POST | `/execution/accounts/{id}/intents` | **(agent phase 3, admin)** revalidate and idempotently submit an IOC intent when live execution is enabled |
| POST | `/execution/accounts/{id}/kill-switch` | **(agent phase 3, admin)** stop or resume new execution for one account |
| POST | `/execution/accounts/{id}/reconcile` | **(agent phase 3, admin)** compare public venue state and auto-stop on daily-loss breach |
| GET | `/execution/intents` | **(agent phase 3)** auditable execution-intent history |
| POST | `/marketplace/strategies` | **(agent phase 4, admin)** publish a paper/live strategy with an explicit fee schedule |
| GET | `/marketplace/strategies` | **(agent phase 4)** comparable strategy returns, benchmark, drawdown, turnover, voices, and fees |
| POST | `/marketplace/strategies/{id}/fees` | **(agent phase 4, admin)** append an execution/performance/management/referral fee accrual |

Phase 5 adds optional Hyperliquid and Lighter signer dependencies in
`apps/api/requirements-execution.txt`. Live sending remains disabled unless
`PURP_EXECUTION_ENABLED=true`; Lighter accounts additionally require their
account index and API-key index. The testnet-first, unaudited Robinhood Chain
queued-vault scaffold lives in `contracts/robinhood-vaults/` and is never
deployed by the application automatically.
| GET | `/markets/best-venues` | **(v2)** best venue per base asset across the universe (powers feed Trade-routing); `asset_class` |
| GET | `/markets/{id}/venue-comparison` | **(v2)** same-asset venues ranked by Execution Score, with best venue + trade links |
| GET | `/markets/{id}/execution-preview` | **(v2)** pre-trade intelligence panel (slippage/funding/liquidity/crowding notes + warnings) |
| GET | `/assets/{base_asset}/venues` | **(v2)** every venue carrying a base asset, ranked by Execution Score |
| GET | `/trade-links/{id}` | **(v2)** resolve a market's external venue link (deep link or venue home) |
| GET | `/alerts` | recent market alerts |
| POST | `/jobs/collect-once` | trigger one collection + scoring pass (synchronous) |
| POST | `/jobs/collect` | fire-and-forget collection (returns immediately; the UI "Refresh data" uses this) |
| GET | `/jobs/collect/status` | background collection status + last result |

## Performance & data freshness

Reads are built to feel instant:

- **Set-based reads** — the "latest snapshot/orderbook/score per market" is loaded
  in a handful of window/group-by queries instead of per-market lookups (which
  was an N+1 over thousands of markets). This alone took a cold `/markets` build
  from ~4.5 s to ~0.5 s.
- **In-memory row cache** — assembled rows are cached and refreshed right after
  each collection, so `/markets`, `/markets/opportunities` and `/markets/regime`
  serve from RAM (warm reads do effectively zero DB work).
- **SQLite tuned** — WAL journal + `synchronous=NORMAL` + composite
  `(market_id, timestamp)` indexes, so collection writes don't block reads and
  "latest" lookups seek instead of scan.
- **Retention** — only the most recent `PURP_SNAPSHOT_RETENTION_PER_MARKET`
  (default 300) snapshots per market are kept, bounding table size.
- **Live feed** — the collector auto-runs every `PURP_COLLECT_INTERVAL_SECONDS`
  (default 300 s) and the homepage silently re-pulls the feed + regime every 30 s,
  so the screener stays current without a manual refresh.

> Tick-level realtime (exchange websockets streaming into a live store) is the
> next step; today's freshness is collection-cadence + instant cached reads.

## Tests

```bash
cd apps/api
pytest -q          # metric formulas, scoring, v2 routing (asset normalizer,
                   # trade links, execution score, venue comparison)
```

## Scoring model (summary)

- **Liquidity** = 40% spread (inverse) + 30% depth±10bps + 20% depth±50bps + 10% book balance
- **Activity** = volume percentile
- **Positioning** = 60% OI level + 40% OI change
- **Funding (quality)** = neutral funding scores high; extreme funding scores low
- **Structure** = small `|basis|` scores high
- **Quality** = 30% liquidity + 20% activity + 15% structure + 15% funding + 10% (calm) volatility + 10% data reliability
- **Interest** = 25% OI expansion + 20% volume expansion + 15% funding distortion + 15% basis distortion + 10% volatility expansion *(aggressor-flow weight reweighted out in MVP)*

Any missing component is dropped and remaining weights are renormalized, so partial
data never crashes the app or unfairly tanks a score.

`basis_bps = (mark - index)/index * 10000` · `spread_bps = (ask - bid)/mid * 10000` ·
`annualized_funding = rate * (24/interval_h) * 365`

## Known limitations

- **MVP venues only:** Binance USD-M and Bybit V5, **linear USDT perps** only.
- **History-dependent metrics need warm-up:** OI change, volume change, realized
  volatility and charts are empty/partial until several snapshots exist. Detail
  charts show *"Not enough historical data yet"* until then.
- **Aggressor / taker-flow** weight is not populated in the MVP (reweighted out).
- **Fallback data:** if a venue API fails, clearly-labeled mock data is generated so
  the dashboard still renders. Mock snapshots carry a `FALLBACK_MOCK_DATA` flag and
  the collection response lists `USING FALLBACK MOCK DATA` in `errors`.
- **No** auth, payments, subscriptions, predictions, or auto-trading (by design).
- Percentile scoring is relative to the *currently collected* universe, not the
  whole market — collect more markets for more meaningful percentiles.

## Recommended next build phase

1. **More connectors:** OKX, then Hyperliquid (fully on-chain, great data), Drift, dYdX.
2. **Real taker-flow** (aggressor buy/sell) to populate the missing interest component.
3. **Rolling baselines** (z-scores vs each market's own history) instead of only
   cross-sectional percentiles, for sharper "abnormal activity" detection.
4. **TimescaleDB hypertables** + a continuous background scheduler (APScheduler) and
   retention/downsampling.
5. **Alerts delivery** (websocket / webhook) and a saved-watchlist view.
6. **Per-venue slippage curves** from full-depth book walks for a true execution-cost score.

---

*Language note: purp.win describes markets as “active”, “crowded”, “clean”, “thin”,
“basis divergence”, “OI expansion” — never “buy”, “short”, “guaranteed”, or
“prediction”. It is a ranking and intelligence layer, not advice.*
