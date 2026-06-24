# purp.win — Build Session Log

**Dates:** 2026-06-22 → 2026-06-23
**Project:** `C:\purp` (FastAPI backend on Railway + Next.js static frontend on Cloudflare Pages)
**Repo:** https://github.com/devrilled/purp
**Span:** commits `45dfbb5` → `23b0e80`

This session took purp.win from a dark "Hot Opportunities" feed to a **Dexscreener-style
perp terminal** with real token logos, a single clean score, an aesthetic-first detail
page, and a **Hyperliquid-style landing** ("Everything perps."). It also stood up
**continuous deployment** and fixed a string of production footguns (localhost-in-bundle,
CORS, sticky-navbar overlap).

---

## TL;DR of what changed

- **Routing**: `/screener` split out as its own page; later the whole product moved into an
  `(app)` route group so a **marketing landing** could own `/`. Feed is now `/feed`.
- **Deploy/CD**: Cloudflare Pages connected to GitHub → every push to `main` auto-builds.
  Fixed the **localhost-in-bundle** footgun (`.env.production`) and a **CORS** block on the
  custom domain.
- **Design**: rebranded to **pink cat + near-black** (pink as the single accent), then a
  **Dexscreener dense table** feed (logos, color-coded columns, sticky header), an
  **app-shell** layout (only the table scrolls), **mobile cards**, and a **single "Score"**
  replacing OPP/QUAL/Risk.
- **Logos**: real ticker logos at **~90% coverage** via a shipped CoinGecko map + FMP stock
  fallback + letter monogram.
- **Detail page**: aesthetic-first rebuild — logo/price/score/sparkline header, **driver
  chips** instead of prose, **chart timeframe selector** (1H/6H/24H/All).
- **Landing**: `/` is now a Hyperliquid-style hero — atmospheric pink glow, serif
  **"Everything perps."**, floating nav, CTAs into the app.
- **Copy/brand**: quant tone (desk-note style, no AI prose), **em-dashes purged**, wordmark
  settled on **`purp.win`** (purp pink, `.win` white).

---

## Timeline / themes

### 1. Screener → its own page (`45dfbb5`)
- Extracted the dense full screener off the homepage into `/screener`; navbar became
  **Feed | Screener**. Homepage stayed the feed (for now).

### 2. Deploy + CD hardening (`c2e6f11`, `76a9cdb`, `68fb186`, `f422f1d`)
- **localhost footgun**: `NEXT_PUBLIC_API_BASE_URL` is inlined at build time; an unset var
  shipped `http://localhost:8000` → the live site hit each visitor's own machine (Chrome
  "access other apps and services" = Private Network Access prompt). Fixed by committing
  **`apps/web/.env.production`** pinning the Railway URL. Sanity check: `grep -rl
  localhost:8000 out` must be empty.
- `.gitignore` for local artifacts (sqlite WAL, tsbuildinfo, `.claude/`).
- Documented Cloudflare Pages **GitHub CD** in the README. Connected the existing `purp-win`
  Pages project to Git (kept the same `*.pages.dev` URL — no separate project / domain
  migration). Build command typo caught: `nmp` → `npm`.

### 3. CORS for the custom domain (`8007681`)
- `https://www.purp.win` was blocked (backend only allowed localhost). Added an
  **origin regex** on the FastAPI CORS middleware matching `purp.win` (apex + subdomains)
  and `*.purp-win.pages.dev`, regardless of the env var. Verified it rejects lookalikes.

### 4. Rebrand: pink cat + near-black (`8982a90`, `4aba226`, `60fb261`, `98626bc`)
- Logo: **pink cat** (`/cat.svg`, `#EF5CA1`) in the navbar + favicon. Palette neutralized to
  near-black; accent switched from Hyperliquid mint to **pink, used only as a nuance**.
- Navbar: dropped the API link; bigger wordmark; fixed the `purp.win` flex-gap spacing.
- Regime strip: dropped `—` placeholders for a shimmer; cleaned the browser tab title.

### 5. Dexscreener-style feed (`7da92f0`, `78f7889`, `661f417`, `90b454c`, `e71a3af`, `a7ab1e0`)
- **Backend**: enriched `/markets/opportunities` with the per-market metrics (price change,
  volume, OI, OI Δ, funding, spread) so the feed could render a full table.
- **Frontend**: dense ranked table with **token avatars**, color-coded columns, clickable
  rows; bucket tabs → segmented pills; a quick token/exchange search; bumped to 50 rows.
- **Overlap fixes**: opaque sticky navbar; then an **app-shell layout** (`h-screen` flex,
  fixed chrome, only the table scrolls) — the real fix for content sliding under the navbar.
  Plus padding nudges and a bucket-tab `overflow-x` ring-clipping fix.

### 6. Mobile feed cards (`0945911`, `a56b182`)
- On small screens the feed renders as **tight two-line cards** (avatar, ticker, price,
  24h, metric pills) instead of a horizontal-scroll table; desktop keeps the table.

### 7. Declutter + quant copy (`c491f4f`)
- Wordmark down to lowercase **`purp`** (temporarily), dropped the redundant "Perp
  Opportunities" heading.
- **One score**: collapsed OPP + QUAL into a single **"Score"** (last column, hover tooltip);
  removed the red **Risk** chip (high risk reads as upside, not a warning — the High Risk
  bucket still filters).
- Copy rewritten to read like a **quant desk note**; **em-dashes purged** (placeholders use a
  middot `·`).

### 8. Real token logos ~90% (`82a0c02`)
- Researched sources against the live 761-asset universe. CoinGecko is comprehensive but not
  ticker-addressable, so we **ship a static map** (`/token-logos.json`, 6521 tokens) loaded
  once and cached, with **ticker normalization** (`1000PEPE`/`kSHIB` → base), an **FMP**
  stock-image fallback for tokenized equities, and a letter monogram for the unlogoable tail
  (commodities, indices, pre-launch points). Measured **89.5%**.

### 9. Detail page: aesthetic-first (`000423c`, `39ed1c0`)
- Card header: **logo + ticker (no `-PERP`) + price/colored 24h + big pink Score + live
  sparkline**.
- Reasoning as **driver chips** (`OI · Vol · Funding · Spread · Basis`) instead of generic
  prose; killed the "Signal" wording. "What to watch" only shows real flags. Dropped the
  12-tile metrics grid; kept exchange comparison + charts.
- **Chart timeframe selector** (1H / 6H / 24H / All), client-side over the loaded series.

### 10. Hyperliquid-style landing (`07fbc31`, `cb4dd49`, `dd7c1ec`, `ad34bfd`, `23b0e80`)
- `/` is now a **marketing landing**: atmospheric near-black hero with a pink glow, floating
  nav, pink cat, and a serif headline **"Everything perps."** over CTAs into the app.
- Product moved into an `(app)` route group with its own app-shell (feed → `/feed`;
  `/screener` and `/markets/detail` URLs unchanged).
- Hero font: switched Instrument Serif → **Newsreader** (semibold) so it reads **bold but not
  loud**. Navbar reverted to simple links; wordmark settled on **`purp.win`** with **purp
  pink, `.win` white**.

---

## Architecture (current)

```
purp/
  apps/
    api/                          FastAPI (Railway)
      app/services/
        queries.py                build_rows (set-based) + cache
        opportunities.py          ranked feed + regime + quant reason/risk (enriched)
        explanations.py           status tags + terse quant explanation
      app/api/routes_markets.py   /markets, /markets/opportunities, /markets/regime, ...
      .env.example
    web/                          Next.js static export (Cloudflare Pages)
      app/
        layout.tsx                root: html/body, Inter + Newsreader fonts (no nav)
        page.tsx                  marketing LANDING ("Everything perps.")
        (app)/
          layout.tsx              app shell (fixed navbar + scrolling main)
          feed/page.tsx           Dexscreener-style feed (table desktop / cards mobile)
          screener/page.tsx       full screener
          markets/detail/page.tsx aesthetic detail (header/sparkline/drivers/charts)
      components/                 feed-table, feed-cards, token-avatar, market-table,
                                  market-detail-chart (+Sparkline), bucket-tabs, regime-strip,
                                  status-tags, score-badge, metric-card
      public/
        cat.svg                   pink cat logo + favicon
        token-logos.json          static CoinGecko symbol→logo map (6521)
      .env.production             pinned NEXT_PUBLIC_API_BASE_URL (Railway)
```

## Routes

| Path | What |
|---|---|
| `/` | marketing landing ("Everything perps.") |
| `/feed` | Dexscreener-style ranked feed (was `/`) |
| `/screener` | full screener (power users) |
| `/markets/detail?id=…` | aesthetic detail page |

## Logo coverage strategy (~90%)

1. static CoinGecko map at `/token-logos.json` (broad, current crypto), ticker-normalized
2. Financial Modeling Prep stock image by ticker (tokenized equities: AAPL/INTC/WTI/MSTR)
3. deterministic letter monogram (commodities, indices, points, ultra-obscure DEX tokens)

---

## Ops / deploy notes

- **CD**: push to `main` → Cloudflare Pages auto-builds (`apps/web`, `npm run pages:build`,
  output `out`). Manual fallback: `npm run pages:deploy`.
- **Transient CF failure**: builds can fail at the *initialize* stage with "unable to submit
  build job" — just **retry the deployment** (not a code issue). A stale CF API token also
  surfaced as an auth error in polling; re-auth via `wrangler`.
- **Railway**: SQLite is ephemeral (wiped each deploy) → auto-collect on startup. This is why
  chart history is short and resets; longer chart ranges need a persistent store.
- **Footgun guard**: after any build, `grep -rl localhost:8000 out` must be empty.

## Open items / next steps

- **Self-updating logo map**: regenerate `/token-logos.json` on a schedule so brand-new
  listings get logos without a manual rebuild.
- **Persistent time-series** (Postgres/Timescale) to make 7D/30D chart ranges meaningful and
  survive backend redeploys.
- **Binance + Drift** still blocked by the Decodo crypto-category proxy block.
- Landing could grow beyond the single hero (sections, stats) if desired.
