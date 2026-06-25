# purp.win — V2 Trade-Routing Session + Handoff

**Date:** 2026-06-24
**Project:** `C:\purp` (FastAPI backend on Railway + Next.js static frontend on Cloudflare Pages)
**Repo:** https://github.com/devrilled/purp
**Branch:** `v2-trade-routing`

This is a **handoff note** — written so work can resume on a different machine.
Local `.claude` memory does **not** travel; this committed doc is the source of truth.

---

## Where the product is

```
V1: Purp tells me what is hot.            ✅ done (discover)
V2: Purp tells me where to trade it.      ✅ done (this branch — compare + route)
V3: Purp lets me preview the order.       ✅ done (this branch — order-intent preview)
V4: Purp routes the trade for me.         ⬜ later
```

V2 = **Trade Routing + Venue Comparison**. Purp sits above venues, ranks the
cleanest venue to execute on, and routes the trader out via external deep links.
**No custody, no API keys, no live order placement.**

---

## What shipped on this branch

### V2.0 — venue comparison + execution routing
Backend services (pure, tested):
- `apps/api/app/services/asset_normalizer.py` — `canonical_base_asset()` groups
  `hyperliquid:SOL-PERP` / `bybit:SOLUSDT` / `okx:SOL-USDT-SWAP` → `SOL`.
- `apps/api/app/services/trade_links.py` — `build_trade_url()` / `resolve_trade_link()`.
- `apps/api/app/services/execution_scoring.py` — **Execution Score**
  (35% liquidity / 20% spread / 15% depth / 10% funding sanity / 10% quality /
  10% reliability) with stale/missing-book/extreme-funding penalties; spread &
  depth ranked relative to the asset's other venues. Plus `execution_confidence()`.
- `apps/api/app/services/venue_comparison.py` — grouping, best-venue selection
  (live-first), per-venue reasons, summary, `best_venues_map()`, execution-preview.

Endpoints (`routes_markets.py`, `routes_assets.py`):
- `GET /markets/best-venues?asset_class=` — best venue per asset (feed routing)
- `GET /markets/{id}/venue-comparison`
- `GET /markets/{id}/execution-preview`
- `GET /assets/{base_asset}/venues`
- `GET /trade-links/{id}`

Extended `queries.build_rows` to carry `liquidity_score` + 10/50bps depth (needed
by execution scoring). Schemas in `schemas.py`.

Frontend:
- `lib/trade-links.ts` — client mirror of the backend link map + `feedTradeTarget()`.
- Detail page restructured: **Intelligence summary → Best venue → Venue comparison
  → Execution preview → charts** (`app/(app)/markets/detail/page.tsx`).
- New components: `trade-button`, `best-venue-panel`, `venue-comparison-table`,
  `execution-preview`.
- Feed (`feed-table`, `feed-cards`) gained a **Trade** action that routes to the
  asset's best venue (batch-resolved once via `/markets/best-venues`), falling back
  to the row's own venue. Wired in `feed/page.tsx` (crypto) + `pre-ipo/page.tsx`.
- Landing copy: "Everything perps. / Discover. Compare. Execute."

### Lane A — hardening (done this session)
- **Verified deep links** for Aster (`asterdex.com/en/trade/pro/futures/{SYMBOL}`)
  and Lighter (`app.lighter.xyz/trade/{COIN}`). The other previously-"Open venue"
  venues (Coinbase Intl, Kraken Futures, Variational — pre-IPO/thin) stay as honest
  "Open venue" because no stable per-market URL was confirmable. **Do not guess
  these — verify before promoting to a deep link.**
- **Execution-score confidence gate**: `low_confidence` + `confidence_note` on
  venue-comparison / best-venues / execution-preview. Triggers on stale data,
  missing order book, incomplete fields, or single-venue (nothing to compare).
  UI shows amber "Verify before routing" in best-venue panel, comparison table,
  execution preview, and the feed Trade tooltip.

---

### V3.0 — order-intent preview (Lane B, done 2026-06-25)
A pre-trade **estimate** panel on the detail page. Still **no custody / no keys /
no live orders** — it computes honest numbers over the cached row + order book and
hands off to the venue deep link.

Backend (pure, tested):
- `apps/api/app/services/order_intent.py` — `build_order_preview()` plus split
  helpers `estimate_slippage()` / `estimate_funding_cost()` / `estimate_liquidation()`.
  - Slippage-from-depth: interpolates marginal price impact across the 10/50 bps
    depth bands on the **taken** side (long lifts ask, short hits bid). Size beyond
    the visible book is flagged `beyond_book` (lower-bound figure), not extrapolated.
    No depth → half-spread floor only, said so. No book+no spread → `None`.
  - Funding signed for the trader (long pays positive funding, short pays negative),
    prorated over `holding_hours`. Liquidation is a rough 1/leverage isolated-margin
    estimate, explicitly excluding maintenance margin/fees. Notional-vs-OI context.
  - Unknown inputs → `None` + a note; never fabricated. Beyond-book lowers confidence.
- Endpoint: `POST /markets/{id}/order-preview` (`routes_markets.py`). Body
  `{side, size_usd|size_base, leverage, holding_hours}`. Invalid input → 400.
  Schemas in `schemas.py` (`OrderPreviewRequest`/`OrderPreviewResponse` + nested).

Frontend:
- `lib/types.ts` + `lib/api.ts` (`api.orderPreview`, POST, no retry).
- `components/order-intent-panel.tsx` — interactive, debounced (350ms) recompute on
  side/size/leverage/hold change, race-guarded by a seq ref. Slotted into the detail
  page as section 5 (between execution preview and charts).

**V3 polish (2026-06-25):**
- **USD / base unit toggle** on the size input (uses the backend's existing
  `size_base`). Switching units converts the current amount at the reference price
  so the position stays ~constant; verified live on `lighter:HYPE` (10000 USD ↔
  156.82 HYPE, and 1 HYPE → $63.78 notional / $12.76 margin).
- **Deep-link size/side params: intentionally NOT added.** No perp venue here has a
  documented, stable URL param to prefill order side/size, and the project rule is
  "don't guess deep links — verify before promoting." The CTA deep-links the market
  only. Revisit per-venue if/when a real param format is confirmed.

Language rule still enforced by tests: `long`/`short` are neutral side labels;
no buy/sell/long-now/short-now/guaranteed/profit/signal.

### Detail-page redesign (2026-06-25)
Reworked the detail page from a generic stack into a desk-terminal layout, taking
cues from Hyperliquid / Lighter. All numbers are now mono (`JetBrains_Mono`, added
as `--font-mono` / `font-mono`).
- **Ticker header** (`app/(app)/markets/detail/page.tsx`): identity + big mono
  price + 24h pill + Quality/Interest/Risk score chips, over a horizontally
  scrollable stat strip (Mark, 24h, 24h Vol, Open Int, Funding, Spread, Basis, Risk).
- **Two-column body**: left = large price chart with timeframe tabs in the card
  header (`ChartPanel` gained `height` + `headerRight` props) plus OI/Funding/Volume
  sub-charts and a "Desk read" note; right = a **sticky trade rail** stacking the
  best-book card, the order ticket, and the conditions panel.
- **Order ticket** (`components/order-intent-panel.tsx`): segmented long/short with
  colored fills, USD/base unit toggle, a **leverage slider** (1–50×), hold presets,
  and a mono label/value readout (Notional, Margin, Est. fill + slippage, Funding,
  Liq. price, Clip vs OI). Funding shows signed (−cost / +credit).
- `best-venue-panel`, `execution-preview` (now "Conditions"), and
  `venue-comparison-table` ("Cross-venue routing") restyled to match.
- **Copy pass to a quant register, no em dashes**, across the surfaced strings in
  `order_intent.py`, `venue_comparison.py`, `execution_scoring.py`, and the frontend
  (e.g. "clip", "book", "Model output on cached book. Not an order, not advice.").
  Test-asserted tokens were preserved (`Verify before routing`, `single venue`,
  `no order book`, `Funding is positive`, etc.).

Gotcha for next session: do **not** run `npm run build` while the preview dev
server is up. They share `apps/web/.next` and the production build corrupts the dev
bundle ("Cannot find module './NNN.js'"). Stop the dev server, `rm -rf .next`,
build, then `rm -rf .next` and restart dev.

## State: known-good

- Backend: **108 tests pass** (`cd apps/api && pytest -q`). New: `test_order_intent.py`
  (16) + `test_routes_order_preview.py` (2, TestClient over a seeded in-memory DB
  using `StaticPool`).
- Frontend: **build passes** (static export, 8 routes) after the redesign; backend
  copy changes kept all **108** tests green.
- Redesign verified **live in-browser** (2026-06-25) on `lighter:ETH` at 1280px:
  ticker header, two-column terminal layout, order ticket (slider/unit toggle),
  and the cross-venue table all render; only console noise is the recharts
  `defaultProps` deprecation warning.
- V3 verified **live in-browser** (2026-06-25): started uvicorn + auto-collect,
  ran the dev server, drove the panel on `variational:BTC`. Long↔short flip,
  size/leverage changes, funding sign flip, liquidation side, beyond-book +
  large-vs-OI warnings all behaved. Only console noise is the pre-existing recharts
  `defaultProps` deprecation warning.

### (prior V2 baseline, for reference)
- Backend was **90 tests pass** (`cd apps/api && pytest -q`).
- Frontend: **build passes**, static export, 8 routes (`cd apps/web && npm run build`).
- Verified end-to-end via FastAPI TestClient (seeded DB) — not via live browser,
  because feed/detail need a backend populated with live exchange data.
- New tests: `test_asset_normalizer.py`, `test_trade_links.py`,
  `test_execution_scoring.py`, `test_venue_comparison.py`.

### Frontend test gap (intentional)
No JS test runner is configured (no jest/vitest). Component tests were not added to
avoid risking the static-export / Cloudflare Pages build. If desired later, add
vitest + @testing-library and test: best-venue panel, trade-button disabled state,
venue-comparison empty state.

---

## Resume on the laptop

```bash
git clone https://github.com/devrilled/purp.git   # or: git pull
cd purp
git checkout v2-trade-routing

# backend
cd apps/api
python -m venv .venv && source .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt          # (or however deps are pinned)
pytest -q                                 # expect 90 passed
uvicorn app.main:app --reload             # serves on :8000, auto-collect on

# frontend (new terminal)
cd apps/web
npm install
npm run dev                               # :3000, expects API at :8000
```

Notes:
- Local DB defaults to `sqlite:///./purp.db`. Auto-collect hits live venue APIs;
  some venues block datacenter IPs (Binance/Drift are disabled in config). On a
  laptop/residential IP more venues should connect directly.
- To populate without waiting: the auto-collect loop runs on startup; or
  `POST /jobs/collect-once` (needs `PURP_ADMIN_TOKEN`).

---

## NEXT (Lane B / V3 is done — pick one)

- **V3 polish**: base-size input mode ✅ done. Deep-link size/side params ⬜ blocked
  on confirming a real per-venue URL format (see above — don't guess). A taker-fee
  line is still open, blocked on per-venue fee data.
- **Lane A leftover**: re-enable Binance (largest venue, disabled for proxy/IP
  reasons in `config.py`) — needs a Binance-reachable proxy.
- **Lane C**: a real price-mover/breakout signal + "Movers" bucket; WebSocket
  streaming for sub-second "live".
- **V4**: Purp routes/executes the trade (custody/keys — a much bigger step).

Language rule (enforced by tests): never buy/sell/long-now/short-now/guaranteed/
profit/signal. Use trade route / venue option / execution path / risk warning /
estimated slippage / funding condition.
