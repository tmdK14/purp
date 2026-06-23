# purp.win — Build Session Log

**Dates:** 2026-06-21 → 2026-06-22
**Project:** `C:\purp` (FastAPI backend on Railway + Next.js static frontend on Cloudflare Pages)
**Repo:** https://github.com/devrilled/purp

This log captures one working session that took purp.win from a black-on-white
perp screener to a dark, mobile-first **Hot Opportunities intelligence feed** with
7-venue data and an optimized, near-instant backend.

---

## TL;DR of what changed

- **UI/UX**: full redesign → Hyperliquid/Lighter-style. Black-on-white first, then
  pivoted to a **dark trading-terminal** look.
- **Product pivot**: homepage is no longer a search-first screener — it opens into a
  ranked **"what's hot, why, and the risk"** feed (mobile-first), with the full
  screener demoted below on desktop.
- **Data**: added **5 working DEX connectors** (Hyperliquid, dYdX, Aster, Lighter,
  Variational) + Drift (proxy-gated). Binance dropped (proxy blocks it).
- **Ops**: auto-collect on startup + interval; fire-and-forget refresh; **backend
  perf overhaul** (reads 4.5s → instant via set-based queries + caching).

---

## Timeline / themes

### 1. Resumed: proxy verification (Binance/Bybit)
- Live API confirmed up; **Bybit real, Binance on mock** (`ProxyError: 403`).
- Root cause (researched later): **Decodo blocks crypto/financial domains by
  category** — not a geo issue. Bybit works through the same proxy; Binance is
  refused at CONNECT. Fix path = Decodo ID-verification on rotating residential, or
  a different proxy. Decision: **drop Binance** for now.

### 2. UI redesign → black-on-white, Hyperliquid-style
- Central token flip (`panel/card/edge/muted/ink`), **Inter** via `next/font`,
  tabular numerals, **mint (`#50d2c1`) accent**.
- Filters moved to a **right-hand panel**; removed the top heading/blurb.
- Wordmark restyled: `purp` upright + `.win` **italic** (Hyperliquid logo move);
  later enlarged to 24px and the "perp market intelligence" pill removed.
- Fixes: TAGS column (cap chips, no mid-word wrap, fixed width), **sticky table
  header** via its own scroll area, multi-select **tag filter** (client-side).

### 3. DEX connectors
- Probed/verified public APIs; implemented under the existing `BasePerpAdapter`:
  - **Hyperliquid** (`info` meta+ctxs / `l2Book`), **dYdX v4** (`/v4/perpetualMarkets`),
    **Aster** (Binance-compatible `fapi`, subclassed), **Lighter** (`orderBookDetails`
    + `funding-rates`), **Variational** (`/metadata/stats`).
  - **Drift**: built but WAF-blocks datacenter IPs → kept out of the default list.
  - **Percolator**: no live public market-data API yet (design-stage) → skipped.
- Live-verified: 1,443 DEX markets, 0 errors.

### 4. Reliability / freshness
- **Fire-and-forget refresh**: `POST /jobs/collect` + `GET /jobs/collect/status`;
  the UI polls + reloads instead of blocking on the multi-minute run.
- **Auto-collect on startup + interval** so a fresh Railway deploy (ephemeral
  SQLite is wiped each deploy) repopulates itself — visitors never see an empty
  screener.

### 5. The pivot: mobile-first Hot Opportunities feed (dark)
- **Backend**: `services/opportunities.py` + `GET /markets/opportunities`
  (`bucket`, `limit`) and `GET /markets/regime`. Ranking =
  `0.70·interest + 0.20·quality + 0.10·reliability` with penalties (low quality,
  wide spread, missing metrics) and exclusions (dead; thin-liquidity only under
  *High Risk*). Generated `main_reason`, `risk_summary`, `risk_level`,
  `metric_pills`. Copy stays descriptive — never buy/sell/long/short.
- **Frontend**: dark theme; homepage = intelligence header + regime strip + bucket
  tabs (Hot / Cleanest / OI Expansion / Crowded Longs / Crowded Shorts / High Risk)
  + opportunity cards. Full screener moved below, **desktop-only** (gated by
  `matchMedia` so the dense table never mounts on mobile). Detail page leads with
  summary → why-hot → risk panel → same-asset **exchange comparison**; charts last.

### 6. Refinement passes (user feedback)
- "Venue" → **"Exchange"** (display only).
- Tabs were "gamified" → thin **underline tabs**; cards showed too much → trimmed
  to **essentials only** (scores, price, risk chip, key pills); detail-on-click.
- "More subtle like HL/Lighter" → **monochrome inline regime strip**, softer
  surfaces/borders, calmer weights.
- **Top 10** opportunities (was 30).
- Mobile bucket switcher → **dropdown** (was cut-off scrolling tabs).

### 7. Backend performance audit + overhaul
- **Finding**: every read endpoint ≈ **4.5 s** — `build_rows()` did an N+1
  (~4 latest-per-market queries × ~2,400 markets ≈ 9,700 queries) on every request,
  no caching. A homepage load ran it 3× ≈ 13 s.
- **Fixes**:
  - Set-based `build_rows` (window query for latest+prev OI; group-by-max joins) —
    cold build **4.5 s → 0.5 s**.
  - **In-memory row cache**, warmed right after each collection — warm reads do
    ~zero DB work (down to the HTTP floor).
  - SQLite **WAL** + `synchronous=NORMAL` + composite `(market_id, timestamp)`
    indexes + bigger page cache.
  - **Retention**: keep last 300 snapshots/market, pruned post-collection.
  - Collector interval 600 → 300 s; homepage **auto-refreshes** feed+regime every
    30 s with a **"Live"** indicator.
- **Measured live (Railway)**: `/markets/regime` 0.23 s (= `/health` floor),
  `/markets/opportunities` ~0.3 s. Was 4–5 s.

---

## Architecture (current)

```
purp/
  apps/
    api/                         FastAPI (Railway)
      app/
        collectors/              binance, bybit, hyperliquid, dydx, aster,
                                 lighter, variational, drift  (BasePerpAdapter)
        services/
          queries.py             build_rows (set-based) + in-memory cache + prune
          opportunities.py       ranked feed + regime + generated reason/risk/pills
          scoring.py             percentile cross-sectional quality/interest scores
          explanations.py        status tags + plain-English explanations
        api/routes_markets.py    /markets, /markets/opportunities, /markets/regime, …
        main.py                  lifespan auto-collect loop + /jobs/collect*
        database.py              engine + SQLite WAL pragmas
        models.py                snapshot tables + composite indexes
        config.py                PURP_* settings
    web/                         Next.js static export (Cloudflare Pages)
      app/
        page.tsx                 Hot Opportunities feed (+ desktop screener)
        markets/detail/page.tsx  intelligence-first detail view
      components/                opportunity-card, bucket-tabs, regime-strip,
                                 market-table, filters, status-tags, score-badge, …
```

## Key API endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/markets/opportunities?bucket=&limit=` | ranked Hot feed (reason/risk/pills/tags) |
| GET | `/markets/regime` | regime summary (scanned, hot, crowded, thin, OI exp.) |
| GET | `/markets` | full screener (filters) |
| GET | `/markets/{id}` | market detail |
| POST | `/jobs/collect` | fire-and-forget collection |
| GET | `/jobs/collect/status` | background collection status |

## Notable config (`PURP_` env)

| Var | Default | Notes |
|---|---|---|
| `ENABLED_VENUES` | `bybit,hyperliquid,dydx,aster,lighter,variational` | binance/drift opt-in |
| `AUTO_COLLECT` | `true` | collect on startup |
| `COLLECT_INTERVAL_SECONDS` | `300` | refresh cadence |
| `SNAPSHOT_RETENTION_PER_MARKET` | `300` | per-market retention |
| `HTTP_PROXY` / `PROXY_USERNAME` / `PROXY_PASSWORD` | — | Decodo (blocks crypto → Binance) |

---

## Commits (this session)

```
152db6f  Mobile bucket switcher: dropdown instead of cut-off scrolling tabs
843fc94  Show top 10 hot opportunities instead of top 30
cb88e5d  Backend perf overhaul: instant cached reads + live feed
63f1087  Quieter dark theme: monochrome regime strip + softer chrome
fde4130  Tighten feed: refined underline tabs + compact metric-only cards
820a50c  Rename user-facing "Venue" label to "Exchange"
4f396b4  Pivot to mobile-first Hot Opportunities feed (dark intelligence layer)
dcaa8f1  Drop Binance from default venues (proxy blocks it)
0568982  Auto-collect on startup so the screener is pre-loaded for visitors
29e76ed  Redo nav bar: larger/lighter wordmark, drop the tagline pill
e3b79b3  Restyle wordmark: italic ".win" like the Hyperliquid logo
efe584f  Subtler, Hyperliquid/Lighter-style table aesthetic
799f31a  Make "Refresh data" fire-and-forget for the full multi-venue universe
603e0bd  Add DEX connectors: Hyperliquid, dYdX, Aster, Lighter, Variational (+Drift)
48648d7  Add multi-select tag filter to the Filters panel
ef32703  Pin table header: give the table its own scroll area
b47b382  Fix TAGS column: cap chips, no mid-word wrap, fit row width
397072f  Point API nav link at Railway backend instead of localhost
102f34d  Redesign web UI: black-on-white, Hyperliquid-style terminal
```

---

## Open items / next steps

- **Binance + Drift**: blocked by the Decodo crypto-category block. Need
  ID-verified rotating-residential (or a Binance-capable proxy), then re-enable via
  `PURP_ENABLED_VENUES`.
- **True tick-level realtime**: exchange **websockets** streaming into a live store.
  Good intermediate step: a fast **ticker-only** pass (one bulk call per exchange,
  no orderbook) every ~30–60 s to refresh prices/funding between full collections.
- Confirm `PURP_ENABLED_VENUES` on Railway matches intent (Binance now appears
  excluded — 1,896 vs 1,901 markets).
