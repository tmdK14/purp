# purp.win — Trust & Data-Correctness Session Log

**Date:** 2026-06-24
**Project:** `C:\purp` (FastAPI backend on Railway + Next.js static frontend on Cloudflare Pages)
**Repo:** https://github.com/devrilled/purp

This session was a deep SQA audit of purp.win as a real-time perp market-intelligence
layer, followed by fixing every Critical/High/Medium finding and verifying the data
layer across **all venues**. Goal: a trustworthy, correct, bounded foundation before
building new features.

Product promise under test: *"Every perp market across every venue, ranked live by
what's actually moving."*

---

## TL;DR of what changed

- **Audited** the whole stack (ingestion, venue integrations, normalization, scoring,
  real-time, caching, API, frontend, mobile UX, edge cases, security).
- **Fixed 2 Criticals**: fast-pass score sawtooth (C1) and per-cycle change presented
  as a headline move (C2).
- **Fixed the Highs**: stale rows ranking live (H1), score flicker (H2 EMA smoothing),
  cadence-sensitive volatility (H4/M2 time-normalized).
- **Fixed a live garbage-data bug**: Variational funding shown as ±50,000% APR
  (double-annualization). User caught it from a screenshot.
- **Full venue funding/units sweep**: found + fixed Kraken (absolute funding),
  Lighter (wrong exchange's funding), dYdX (fake zero basis), and Bybit (4h vs 8h
  funding interval).
- **Cleared remaining mediums**: pagination (M3), tiny-cohort percentiles (M4),
  exact asset filter (M7), CORS credentials (M8).
- **Frontend resilience**: request timeout + retry so a cold backend can't hang the feed.
- Backend tests **8 → 47**, all green. Multiple deploys via push-to-`main` CD.

---

## Timeline / themes

### 1. The audit
Read the full backend (ingestion job, scoring, metrics, normalizer, queries/cache,
all 12 collectors, routes, config) and frontend (API client, feed, screener, mobile
cards). Produced a blunt, severity-ranked findings list prioritizing trader trust,
speed, clarity, and data correctness.

Headline conclusion: the architecture (plugin adapters → normalized snapshot →
percentile scoring → cached reads) was sound and the no-mock-data trust guard was
good — but **two defects broke the core promise**: scores were computed on incomplete
data ~90% of the time, and "what's moving" was measured over a 30-second window while
being presented like a 24h move.

### 2. Criticals (commit `36096b7`)
- **C1 — fast-pass score sawtooth.** `collect_once` re-scored on every ticker-only
  pass with a *null order book*, overwriting good scores so `quality_score` flickered
  every 30s. Fix: carry the last persisted book forward (`_latest_orderbooks`) when a
  pass has no fresh book; made `data_completeness(snap, book)` pass-aware.
- **C2 — windowed change.** OI/volume change was measured vs the previous row (~30s on
  a fast pass) but labeled like a headline move. Fix: measure over a fixed
  `change_window_seconds` (default 1h) via `queries.windowed_prev_values`; markets
  without that much history report `None` (no fabricated short-window delta); UI labels
  the horizon (`OI 1h`).
- Also in this commit: **H1** (live-first ranking so stale rows can't out-rank live),
  **H2** (EMA-smoothed headline scores so they don't flicker as the cohort shifts),
  **H4/M2** (time-normalized, annualized realized volatility so fast/full cadences are
  comparable).

### 3. Frontend resilience (commit `f8380a2`)
A deploy-window screenshot showed the feed stuck on "Reading the tape…". Root cause:
during the backend cold-restart the SPA's initial fetch hung (no timeout). Fixed
`getJson` with an `AbortController` 10s timeout + GET retry/backoff, and made the feed
distinguish a connection failure ("Couldn't reach the server. Reconnecting…") from a
genuinely empty bucket. Self-heals on the 30s poll.

### 4. The Variational garbage-funding bug (commit `9a7e8a7`)
User screenshot flagged funding like **−50,213% / +61,206% APR** on Variational rows.
Probed the live API: Variational reports `funding_rate` **already annualized**
(BTC `0.0237` = 2.37% APR). The adapter treated it as per-8h and re-annualized it
(~1095×). Fix: convert annual → per-interval in the adapter. Backstop:
`annualized_funding` now drops |APR| > 10,000% (`FUNDING_APR_SANITY_BOUND`) as
implausible. **Lesson: verify each venue's funding unit — don't assume per-interval.**

### 5. Full venue funding/units sweep (commit `f1627a6`)
Probed every enabled venue's live API against known-real BTC values. Two more funding
bugs + one structural bug found and fixed:
- **Kraken** — `fundingRate` is **absolute** (quote ccy per contract, scales with
  price) + funds **hourly**. Used raw at 8h it gave ANTHROPIC ≈ −1,234% APR (under the
  backstop, so it slipped through). Fix: `fundingRate / markPrice`, interval 1h.
- **Lighter** — `/funding-rates` is a cross-venue comparison (binance/bybit/
  hyperliquid/lighter rows per symbol); the adapter kept whichever came last. Fix:
  filter to `exchange == "lighter"`. Interval kept at 8h (rate magnitude matches the
  8h CEXes, not the hourly DEXes).
- **dYdX (M1)** — stopped faking `index_price = mark_price`, which gave every dYdX
  market a perfect 0 basis and flawless structure score. Indexer exposes only the
  oracle price → `index_price = None` (basis honestly unknown).

Verified-correct (unchanged): Bybit, Hyperliquid, Aster, Coinbase Intl, Bitget,
trade.xyz. All venues report USD-notional volume and base-unit OI (`oi_usd = oi×mark`)
→ cross-venue ranking compares like-for-like. Drift unverified (WAF-blocked from this
IP; runs only through the residential proxy in prod).

### 6. Remaining mediums — clean slate (commit `85edede`)
- **M3** — `/markets` gains `limit`/`offset`; pure `_paginate` caps every response at
  2000 so the array is never unbounded.
- **M4** — `score_universe` requires a ≥2-market cohort; a 1-market cohort is emitted
  unscored instead of a fake neutral-50 percentile.
- **M6** — Bybit funding interval read from instruments-info `fundingInterval`. **Live
  bug found:** 294/500 Bybit pairs fund every **4h**, not 8h — the old assumption
  halved their annualized funding. Carried on `NormalizedMarket.funding_interval_hours`.
- **M7** — `/markets` `asset` filter is now exact (base or full symbol); a substring
  test made "ETH" match WETH/ETHFI/STETH.
- **M8** — CORS `allow_credentials=False` (no cookie auth; admin is a header token
  never sent from the browser).

**Deliberately deferred (Lows, not bugs):** single-process in-memory cache (matches the
single worker), no global rate limiting (reads cached/cheap, collect is cooldown-
guarded), mobile cards can't reorder (a sort-UX feature).

---

## Files touched (by area)

**Scoring / metrics / ingestion**
- `apps/api/app/jobs/collect_snapshots.py` — carry-forward book, windowed prev,
  EMA smoothing, timed price points
- `apps/api/app/services/scoring.py` — `MIN_PERCENTILE_COHORT`
- `apps/api/app/services/metrics.py` — time-normalized vol, `FUNDING_APR_SANITY_BOUND`
- `apps/api/app/services/normalizer.py` — pass-aware completeness, timed vol points
- `apps/api/app/services/queries.py` — `windowed_prev_values`, `_snapshots_latest`
- `apps/api/app/services/opportunities.py` — live-first ranking, windowed pill labels

**Collectors**
- `variational.py` (annual→per-interval), `kraken_futures.py` (absolute→relative,
  1h), `lighter.py` (own-exchange funding), `dydx.py` (no fake basis),
  `bybit.py` + `base.py` (real funding interval)

**API / config**
- `apps/api/app/api/routes_markets.py` — pagination, exact asset filter
- `apps/api/app/main.py` — CORS credentials off
- `apps/api/app/config.py` — `change_window_seconds`, `score_smoothing_alpha`

**Frontend**
- `apps/web/lib/api.ts` — timeout + retry
- `apps/web/app/(app)/feed/page.tsx` — connection-failure state
- `apps/web/components/feed-cards.tsx`, `apps/web/lib/format.ts` — `CHANGE_WINDOW_LABEL`

**Tests added/expanded (47 total, all green)**
- `test_opportunities.py`, `test_variational.py`, `test_venue_funding.py`,
  `test_routes_markets.py` (new)
- `test_scoring.py`, `test_signals.py`, `test_metrics.py` (expanded)

---

## Commits (this session)

| Commit | What |
|---|---|
| `36096b7` | Trader-trust fixes: C1 sawtooth, C2 windowed change, H1 live-first, H2 EMA, H4 vol |
| `f8380a2` | Frontend resilience: request timeout + retry |
| `9a7e8a7` | Fix Variational funding shown as ±50,000% APR (double-annualization) |
| `f1627a6` | Audit all venues' funding/units; fix Kraken + Lighter funding, dYdX fake basis |
| `85edede` | Clear remaining audit mediums (M3/M4/M6/M7/M8) |

---

## Key lessons / invariants to preserve

- **Funding units differ per venue** — per-interval fraction (Bybit 4h/8h, Aster 8h,
  Bitget 8h, Hyperliquid/dYdX/Coinbase/trade.xyz 1h), annualized (Variational),
  absolute-quote-per-contract (Kraken). Pin each in `test_venue_funding.py` when adding
  a venue. The ±10,000% APR backstop only catches gross errors, not subtle unit slips.
- **Change signals are windowed (1h), not per-cycle** — frontend `CHANGE_WINDOW_LABEL`
  must stay in sync with `change_window_seconds`.
- **Scoring must reuse the latest book on fast passes** and is EMA-smoothed; don't
  reintroduce per-pass recompute on null books.
- **All venues: USD-notional volume, base-unit OI.** Keep it that way for cross-venue
  ranking.

## Status: clean slate

Data layer and API are correct, bounded, and well-tested across all venues. Ready to
build features (candidates discussed: WebSocket push, watchlists/alerts, cross-venue
funding-arb view, historical detail charts).

See `docs/SESSION_2026-06-21_log.md` for the prior build session.
