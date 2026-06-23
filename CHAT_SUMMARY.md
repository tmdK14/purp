# purp.win MVP — Build Log

**Date:** 2026-06-20  
**Project:** `C:\purp`

---

## What Was Built

A Dexscreener-style perpetual futures market screener ranking markets by:
- **Market Quality Score** — how clean/tradable is this market
- **Opportunity/Interest Score** — is something interesting happening now

**Stack:**
- Backend: FastAPI + SQLModel + SQLite (Railway)
- Frontend: Next.js 14 + TypeScript + Tailwind + Recharts (Cloudflare Pages)
- Connector/adapter pattern: `BasePerpAdapter` → `NormalizedSnapshot`

---

## Architecture

```
apps/
  api/          FastAPI backend (Railway)
    app/
      collectors/   binance.py, bybit.py, base.py
      jobs/         collect_snapshots.py
      services/     scoring.py, normalizer.py, explanations.py, fallback.py
      models.py
      config.py
      main.py
    start.py        THE Railway port fix
    Dockerfile
    railway.toml
  web/          Next.js frontend (Cloudflare Pages)
    app/
      page.tsx
      markets/detail/page.tsx   (static route via ?id= query param)
    components/
      market-table.tsx
    lib/api.ts
    next.config.mjs
    wrangler.toml
```

---

## Key Technical Decisions

### Railway `$PORT` Fix
Railway injects `$PORT` as an env var. Docker `CMD ["uvicorn", "--port", "$PORT"]` is exec'd without a shell — `$PORT` is passed literally and uvicorn crashes. Fix: `start.py` reads `os.environ.get("PORT", "8000")` in Python.

```python
# apps/api/start.py
import os
import uvicorn
if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)
```

### Static Export for Cloudflare Pages
`@cloudflare/next-on-pages` requires Next ≥14.3 but we're on 14.2.35. Used plain static export instead — no edge adapter needed since all data is fetched client-side.

```js
// next.config.mjs
output: "export"
images: { unoptimized: true }
trailingSlash: true
```

### Dynamic Routes → Static Routes
`/markets/[id]` is incompatible with static export. Replaced with `/markets/detail?id=<symbol>` using `useSearchParams()` in a `<Suspense>` wrapper.

### All Perp Pairs (not just top 40)
Binance: bulk `/fapi/v1/ticker/24hr` + `/fapi/v1/premiumIndex` for ALL pairs, per-symbol OI+orderbook only for top-N.  
Bybit: bulk `/v5/market/tickers` for ALL pairs (includes OI), per-symbol orderbook for top-N only.  
`max_markets_per_venue=0` means unlimited.

### Exchange IP Blocking + Decodo Proxy
Binance returns 451, Bybit returns 403 from Railway datacenter IPs. Fix: route collectors through Decodo residential proxy. Password contains `=` → URL-encode credentials.

```python
# _build_proxy_url() in collect_snapshots.py
from urllib.parse import quote, urlsplit, urlunsplit
user = quote(settings.proxy_username, safe="")
pwd = quote(settings.proxy_password, safe="")  # '=' → '%3D'
```

---

## Configuration (`PURP_` prefix env vars)

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./purp.db` | |
| `ENABLED_VENUES` | `binance,bybit` | comma-separated |
| `MAX_MARKETS_PER_VENUE` | `0` | 0 = unlimited |
| `ORDERBOOK_TOP_N` | `250` | per-symbol enrichment cap |
| `HTTP_PROXY` | `""` | e.g. `http://gate.decodo.com:10001` |
| `PROXY_USERNAME` | `""` | URL-encoded automatically |
| `PROXY_PASSWORD` | `""` | URL-encoded automatically |
| `CORS_ORIGINS` | `http://localhost:3000,...` | |

---

## Bugs Fixed

| Bug | Root Cause | Fix |
|---|---|---|
| `$PORT` not expanding | Railway exec'd CMD without shell | `start.py` reads `os.environ` |
| Railway building Nixpacks | Missing builder config | `builder = "DOCKERFILE"` in `railway.toml` |
| Cloudflare Pages project not found | Not created yet | `wrangler pages project create purp-win` |
| `@cloudflare/next-on-pages` peer dep | Requires Next ≥14.3, we have 14.2.35 | Plain `output: "export"` |
| `DetachedInstanceError` (SQLAlchemy) | ORM objects accessed after session closed | Call `build_features()` inside session |
| Next.js 15 `use(params)` pattern on Next 14 | Wrong API version | `params.id` directly (no `use()`) |
| Binance 451 + Bybit 403 | Railway datacenter IP blocks | Decodo residential proxy |
| `=` in Decodo password breaks proxy URL | Raw embedding | `urllib.parse.quote()` |

---

## Deployed URLs

- **Frontend:** Cloudflare Pages (`purp-win`)
- **Backend:** `https://purp-api-production.up.railway.app`

---

## Pending: Proxy Verification

User needs to:
1. Change Decodo location to non-US (Germany or Singapore) — avoid Binance 451
2. Set Railway variables:
   - `PURP_HTTP_PROXY=http://gate.decodo.com:10001`
   - `PURP_PROXY_USERNAME=sp8mrac8e9`
   - `PURP_PROXY_PASSWORD=<full password>`
3. Confirm Railway redeploy

Then POST `https://purp-api-production.up.railway.app/jobs/collect-once` and verify:
- `errors: []` (no 451/403)
- `markets_seen` in the hundreds (not 10, which is the fallback mock signature)

---

## Commits (this session)

```
1329d72  Add optional outbound proxy for collectors (PURP_HTTP_PROXY)
b4155cf  List every Binance/Bybit perp pair
b7c4dff  Add Python start launcher that reads PORT in-process
04aac1e  Use Dockerfile builder on Railway so $PORT expands
5b05200  Bind $PORT in API Dockerfile for Railway/cloud hosts
```
