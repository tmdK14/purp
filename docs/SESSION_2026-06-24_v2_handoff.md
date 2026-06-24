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
V3: Purp lets me execute it.              ⬜ next (order-intent preview)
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

## State: known-good

- Backend: **90 tests pass** (`cd apps/api && pytest -q`).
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

## NEXT: Lane B — V3 order-intent preview (start here)

Goal: the bridge from "where" to "execute", still **no custody / no keys / no live
orders**. A pre-trade order-intent panel on the detail page:

1. Inputs: side (long/short — descriptive, not advice), size (USD or base), leverage.
2. Outputs (computed, honest): estimated entry cost, **slippage-from-depth** (reuse
   the 10/50bps depth already on rows + `execution_scoring.total_depth`), funding
   cost over a holding period, liquidation-distance estimate, notional vs available
   OI. Mark unknowns as "unknown" + lower confidence — never fabricate.
3. CTA: still hands off to the venue deep link (carry size/side in the URL where the
   venue supports query params; otherwise just deep-link the market).
4. Backend: an `order_intent` service + `POST /markets/{id}/order-preview` (pure
   calc over the cached row + order book). No state stored.

Also still open from the roadmap (not blocking Lane B):
- **Lane A leftover**: re-enable Binance (largest venue, disabled for proxy/IP
  reasons in `config.py`) — needs a Binance-reachable proxy.
- **Lane C**: a real price-mover/breakout signal + "Movers" bucket; WebSocket
  streaming for sub-second "live".

Language rule (enforced by tests): never buy/sell/long-now/short-now/guaranteed/
profit/signal. Use trade route / venue option / execution path / risk warning /
estimated slippage / funding condition.
